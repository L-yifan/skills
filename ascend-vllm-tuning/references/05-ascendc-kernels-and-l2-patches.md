# 05 — 算子剖析、L2 补丁与 Ascend C 自定义内核手册

> 适用场景：配置与图调度进入平台期，需要定位 NPU 非 MatMul 热点、注入进程安全的 L2 补丁，或编写并热加载自定义 Ascend C / Host SIMD 算子。

## 1. 先量后改与框架 OOT 核查
1. **硬件真实 Trace 拆解**：使用 `torch_npu.profiler` 导出 `kernel_details.csv` / `op_statistic.csv`，按 `(OP Type, Input Shapes)` 聚合排序；**仅对占单步 NPU 时长比例可观的非 MatMul 热点投入开发**，用事实排除占比可忽略的猜想。
2. **先查框架遗漏的原生 OOT 算子**：动手写自定义核前，先读当前环境 `vllm_ascend/ops/` 与模型 `DecoderLayer.forward` 源码，确认是否存在 `torch_npu` 已提供但框架遗漏的融合算子（如 `npu_geglu`），或相邻 `hidden_states + residual` 与 `RMSNorm` 分离调用且中间无 `layer_scalar` 缩放的场景（可直接改用两参数 `norm(hidden_states, residual)` 映射至 `npu_add_rms_norm`）。
3. **无状态快速路径与布局直通**：对无续写需求且零初始状态的纯 Prefill/Pooling 请求，可在 `Meta` 构建期通过纯 CPU 字段（如 `num_computed_tokens_cpu`）零同步判定后，跳过 `conv/KV/SSM` 状态读写并以目标内核原生连续布局直通调用（保留原生微基准与 `0`-diff 校验）。

## 2. 多进程安全的 L2 运行时补丁
- **惰性模块钩子**：`spawn`/`fork` 架构下，API 主进程切勿提前导入会触发 NPU 初始化的模块；L2 补丁通过 `sys.meta_path`（`MetaPathFinder`）惰性注入，仅在 Worker 真正加载目标模块时挂载，并用 `print(..., flush=True)` 确认激活。
- **非侵入 Overlay 与权限处理**：对 `vllm_ascend` 的源码级修改优先输出至独立 `PYTHONPATH` overlay 目录保持容器 rootfs 洁净；非 root 容器对系统自定义算子目录无写权限时，优先将编译/加载路径重定向至可写数据盘；基准评测期严禁在 `sitecustomize.py` 中用 `try/except` 静默回退至 `torch_npu` 原生算子（须显式报错退出，仅在显式关闭评测开关的生产容灾模式下允许记日志降级）。

## 3. Triton-Ascend 轻量融合与 Ascend C 双构建路径

### 3.1 优先评估 Triton-Ascend（访存受限融合快路径）
对逐元素、归一化与门控残差等访存受限热点（如 FP32-in-register `RMSNorm + AdaLN + Gated Residual`），优先编写短小 Triton-Ascend 内核而非直接手写 C++ Ascend C（冷编译仅 ~1–3s 即可逼近 80%+ HBM 带宽）：
- **落盘文件约束**：`@triton.jit` 内核必须定义在磁盘 `.py` 模块中，不可经 `python -` 标准输入执行（否则 `inspect.getsourcelines` 失败）。
- **达芬奇 UB 分块防溢出**：AI Core 物理 UB 较小（如 192 KB），大 `BLOCK_M` 易报 `ub overflow`；对 `D≈2048` 行宽优先从 `BLOCK_M=2/4` 起扫，并将相邻“残差回写 + 下一次 Norm/AdaLN”合并入单核复用寄存器、省掉整趟 HBM 往返。
- **杜绝伪广播膨胀**：若调制向量（如扩散模型时间步 `temb`）在序列维 `S` 上全同，严禁先 `.expand(S)` 物化再算逐层调制，须保持 `(1, 1, D)` 标量形态直接广播进融合核。

### 3.2 Ascend C 双构建路径与选型

| 路径 | 适用场景 | 核心机制 |
|---|---|---|
| **路径 A（默认推荐）**<br>单步 CMake + `TORCH_LIBRARY` | 独立算子库、标准 `torch.ops` 调用、无需修改 ACLNN 队列 | `ascendc_library(... STATIC)` + `add_library(... SHARED torch_bridge.cpp)` + `ACLRT_LAUNCH_KERNEL`（取 `c10_npu::getCurrentNPUStream().stream()`）+ `TORCH_LIBRARY_IMPL(ns, PrivateUse1, m)` + `torch.ops.load_library()` |
| **路径 B（热编 / ACLNN）**<br>两阶段 JIT + `SetCustomHandler` | 容器内按源码 mtime 动态热编、或需接入 `at_npu::native::OpCommand` 异步队列 | ① `ascendc_library(... SHARED)` 编算子库；② Python `ctypes.CDLL(..., RTLD_GLOBAL)` 预加载后用 `torch.utils.cpp_extension.load`（按 mtime 跳重编，产物落数据盘）；③ 异步闭包**仅捕获裸 `data_ptr()` 与 POD 标量**，严禁持有 `at::Tensor` 引用防显存泄漏 |

**路径 A 设备无关 `CMakeLists.txt` 骨架**（`-DSOC_VERSION` 由 `torch.npu.get_device_name(0)` 动态探测传入）：
```cmake
cmake_minimum_required(VERSION 3.16)
project(custom_npu_ops LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 17)
set(SOC_VERSION "" CACHE STRING "Probed SoC version")
set(RUN_MODE "npu" CACHE STRING "")
set(ASCEND_CANN_PACKAGE_PATH "$ENV{ASCEND_HOME_PATH}" CACHE PATH "")
set(ASCEND_PYTHON_EXECUTABLE "python3" CACHE FILEPATH "")

if(EXISTS ${ASCEND_CANN_PACKAGE_PATH}/tools/tikcpp/ascendc_kernel_cmake)
    set(ASCENDC_CMAKE_DIR ${ASCEND_CANN_PACKAGE_PATH}/tools/tikcpp/ascendc_kernel_cmake)
else()
    set(ASCENDC_CMAKE_DIR ${ASCEND_CANN_PACKAGE_PATH}/compiler/tikcpp/ascendc_kernel_cmake)
endif()
include(${ASCENDC_CMAKE_DIR}/ascendc.cmake)
ascendc_library(custom_kernels STATIC my_kernel.cpp)

execute_process(COMMAND ${ASCEND_PYTHON_EXECUTABLE} -c "import torch; print(torch.utils.cmake_prefix_path)"
    OUTPUT_STRIP_TRAILING_WHITESPACE OUTPUT_VARIABLE TORCH_CMAKE_PREFIX_PATH)
find_package(Torch REQUIRED HINTS ${TORCH_CMAKE_PREFIX_PATH})
execute_process(COMMAND ${ASCEND_PYTHON_EXECUTABLE} -c "import os, torch_npu; print(os.path.dirname(torch_npu.__file__))"
    OUTPUT_STRIP_TRAILING_WHITESPACE OUTPUT_VARIABLE TORCH_NPU_PATH)

add_library(custom_npu_ops SHARED torch_bridge.cpp)
target_include_directories(custom_npu_ops PRIVATE ${TORCH_INCLUDE_DIRS} ${TORCH_NPU_PATH}/include
    ${ASCEND_CANN_PACKAGE_PATH}/include ${ASCEND_CANN_PACKAGE_PATH}/aarch64-linux/include ${ASCEND_CANN_PACKAGE_PATH}/x86_64-linux/include)
target_link_directories(custom_npu_ops PRIVATE ${TORCH_NPU_PATH}/lib
    ${ASCEND_CANN_PACKAGE_PATH}/lib64 ${ASCEND_CANN_PACKAGE_PATH}/aarch64-linux/lib64 ${ASCEND_CANN_PACKAGE_PATH}/x86_64-linux/lib64)
target_link_libraries(custom_npu_ops PRIVATE custom_kernels ${TORCH_LIBRARIES} torch_npu ascendcl)
target_compile_options(custom_npu_ops PRIVATE ${TORCH_CXX_FLAGS} -O3)
```

## 4. 达芬奇通用微架构法则（去硬编码容量与核数）
1. **32B 对齐静态 UB 竞技场（`UbAlloc`）**：避免动态队列碎片，分配单个 `TBuf<TPosition::VECCALC>` 按 32 字节对齐静态切片，总工作集相对当前设备 `ub_size` 留出 **15%–20% 编译器临时空间余量**；GQA/Tile 场景将 K/V 驻留 UB 复用，降低 HBM 读放大；启用 `BUFFER_NUM=2`（`TQue<2>`）双缓冲并在核内直读非连续步长，消除前置 `.contiguous()` 拷贝：
   ```cpp
   template <typename T>
   __aicore__ inline AscendC::LocalTensor<T> UbAlloc(
       AscendC::TBuf<AscendC::TPosition::VECCALC>& buf, uint32_t n, uint32_t& off) {
       auto t = buf.GetWithOffset<T>(n, off);
       off += ((n * static_cast<uint32_t>(sizeof(T)) + 31u) / 32u) * 32u;
       return t;
   }
   ```
2. **零 `PIPE_ALL` 同步纪律**：`PipeBarrier<PIPE_ALL>()` 会同时排空 MTE2/Vector/Scalar，是手写核头号杀手。向量间仅在存在 RAW 冒险时使用 `PipeBarrier<PIPE_V>()`（交错独立通道隐藏延迟）；向量→标量先批量完成 `WholeReduceSum`，再发**单次** `SetFlag/WaitFlag<HardEvent::V_S>` 读取 UB；MTE3 写回先在 UB 聚拢再 `DataCopyPad` 避伪共享。
3. **动态多核 Split-K 与 AIV vs Cube 选型**：
   - 当并行粒度远小于当前设备可用 AIV 核数（如 `B * S < GetBlockNum() / 2` 的小批长上下文 Decode）时，沿 K 维切分到全部 AIV 核并行算局部 `(O_k, m_k, l_k)`，再用第二阶段核做精确 log-sum-exp（LSE）归约。
   - **AIV vs Cube 选型**：访存受限（Decode、元素级融合）走纯 AIV，并显式用 `KERNEL_TYPE_AIV_ONLY` 编译以压低 `NPUGraph` 内核发射延迟；算力受限（大 GEMM、大 `S` Prefill）交回 Cube 算子（如 FIA）或 Cube+Vector 混合核。
4. **精度对齐、图兼容 P2P 与 Host SIMD**：
   - 归一化融合核须对齐原生算子（如 `aclnnReduceSum`）的分块折叠顺序并配合 `CAST_RINT` 逼近 BF16 零 ULP 漂移。
   - 双卡小张量归约可用 `aclrtIpcMemGetExportKey` / `ImportByKey` + 无原子握手实现图兼容单核 P2P，或 `dlopen("liblcal.so")` 直调 LCCL 并在大张量时回落 HCCL。
   - 面向多核宿主的 CPU 前处理扩展，按 `uname -m` 选用目标 SIMD 指令（NEON/AVX2），配合缓存行对齐原子变量的无锁条带波前并行替代全局行屏障。
