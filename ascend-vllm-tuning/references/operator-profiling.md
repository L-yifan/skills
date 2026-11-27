# Ascend NPU 算子剖析与 L2 运行时补丁不变式

> 当配置层与调度优化进入平台期、需要验证算子融合或自定义 kernel 价值时查阅本参考；禁止未经硬件剖析直接假设热点位置。

## 1. 先量后改（Measure Before Patching）

1. **硬件真实 Trace 拆解**：使用 `torch_npu.profiler` 导出真实设备 Trace CSV（`kernel_details.csv` / `op_statistic.csv`），按 `(OP Type, Input Shapes)` 聚合排序；**仅对占单步 NPU 时长比例可观的非 MatMul 热点投入开发**，先用事实排除掉占比可忽略的算子猜想。
2. **优先核查框架遗漏的原生 OOT 算子与残差融合**：动手写自定义 Triton/Ascend C 内核前，先读取当前容器已安装的 `vllm_ascend/ops/` 与模型 `DecoderLayer.forward` 源码，确认是否存在 `torch_npu` 已提供但框架遗漏的融合算子（如 `npu_geglu`），或**相邻 `hidden_states + residual` 与 `RMSNorm` 分离调用但无中间缩放因子**的场景（可直接改用两参数 `norm(hidden_states, residual)` 映射至 `npu_add_rms_norm`，须先确认层间 `layer_scalar` 等缩放不在其间）。
3. **布局直通、异构视觉分桶与无状态快速路径**：结合 Profiler `op_statistic` 与底层算子输出布局检查冗余转置与无意义状态写回；对多图并发批处理中因分辨率异构退化为逐张循环的视觉编码器，按 `(pixel_values.shape, pixel_position_ids.shape)` 分桶后同构批前向并按原序回填（保留 `0`-diff 单测与原生回退）；对无续写需求且零初始状态的纯 Prefill/Pooling 请求，可在 `Meta` 构建期通过纯 CPU 字段（如 `num_computed_tokens_cpu`）零同步判定后，跳过 `conv/KV/SSM` 状态读写并以目标内核原生连续布局直通调用，同时保留纯原生微基准与 `0`-diff 校验。

## 2. 多进程、编译器与数值安全不变式

1. **惰性模块钩子与子进程安全**：在使用 `spawn`/`fork` 启动引擎核心子进程的架构中，API 主进程/路由进程切勿提前导入会触发 NPU 运行时初始化的底层模块；L2 运行时补丁建议通过 `sys.meta_path`（`MetaPathFinder`）实现惰性注入，仅在目标工作进程真正加载框架模块时才挂载补丁，并在子进程内使用 `print(..., flush=True)` 配合日志确保激活可观测。
2. **Dynamo 静态图追踪约束**：所有参与图编译的运行时方法（如 `forward_oot`）严禁出现依赖 Tensor 属性（如设备、数值）的控制流分支，仅允许基于静态模块配置属性做条件分支；勿在未初始化引擎配置上下文前测试实例化 `CustomOp`。
3. **AOT 编译缓存隔离（关键）**：框架的图编译磁盘缓存通常只哈希配置与磁盘源码文件，不感知内存中的运行时 monkey-patch；凡启用/变更内存算子补丁，必须在启动脚本中按补丁标识动态隔离 `VLLM_CACHE_ROOT` / `ASCEND_CACHE_PATH` 目录，防止命中旧缓存导致补丁静默失效。
4. **可回退与上下文防护**：所有 L2 补丁必须保持幂等、支持环境变量一键回退，并在读取仅在前向阶段有效的上下文状态前做好异常防护。
5. **数值漂移归因法**：当融合算子相对未融合 BF16 基线出现概率漂移时，同时构造 `CPU FP32` 精确参考与 `PyTorch NPU BF16` 参考做双路比对，先区分“真实计算 bug”与“融合算子减少中间 BF16 舍入误差带来的正向精度变化”，最终以全量数据集 L2 指标为准。

## 3. 自定义 C++ / Ascend C 算子编写与容器内 JIT 热挂不变式

> 当确认存在可观非 MatMul 热点，或需引入框架未暴露的融合算子/P2P 通信核、且容器无法预装外部 wheel 时，按以下不变式编写与热加载内核。

1. **两阶段容器内 JIT 构建与非侵入 Overlay**：
   - **构建阶段**：自动探测 CANN 根目录与当前 SoC 型号（`torch.npu.get_device_name(0)`），通过 CMake `ascendc_library(... SHARED)` 编译 Ascend C 算子共享库。
   - **加载阶段**：Python 侧先以 `ctypes.CDLL(..., RTLD_GLOBAL)` 预加载 Ascend C `.so`，再通过 `torch.utils.cpp_extension.load` JIT 编译 C++ 绑定扩展（链接 `-ltorch_npu` 与自定义 `.so` 并设置 `-Wl,-rpath`），基于构建目录 mtime 校验跳过未修改的重复编译；所有编译产物落盘至大容量数据盘。
   - **非侵入式框架补丁与权限回退**：对 `vllm_ascend` 的源码级修改优先输出至 `--output-dir` 下的独立 `PYTHONPATH` overlay 目录，保持容器 rootfs 洁净；非 root 容器若对系统 `_cann_ops_custom/vendors` 权限受限，须在 `sitecustomize.py` 中捕获异常并自动回退至 `torch_npu` 原生算子（如 `npu_add_rms_norm`）。
2. **异步派发零泄漏不变式**：
   - 使用 `at_npu::native::OpCommand::SetCustomHandler` 异步入队时，lambda **仅捕获裸 `data_ptr()` 与 POD 标量**，严禁在异步任务闭包中持有 `at::Tensor` 引用（防止任务队列持有张量导致显存泄漏或释放竞态），并在当前 NPU 流上调用 `extern "C"` launch 入口。
3. **片上 UB、纯 AIV 编译与精度对齐**：
   - **片上双缓冲与步长感知**：严控单核 Unified Buffer（UB）占用在安全阈值内并启用 `BUFFER_NUM=2`（MTE2 / PIPE_V / MTE3）双缓冲流水；在融合核中内联处理非连续步长读取，消除前置 `.contiguous()` 显存拷贝。
   - **纯 AIV 编译降发射开销**：不涉及 Cube 计算的纯向量或通信融合核，显式使用 `KERNEL_TYPE_AIV_ONLY` 编译，可大幅压低 `NPUGraph` 内的核函数发射延迟。
   - **归约对齐与图兼容 P2P**：涉及高精度归一化的融合核须对齐原生算子（如 `aclnnReduceSum`）的分块折叠顺序并配合 `CAST_RINT` 逼近 BF16 零 ULP 漂移；双卡小张量归约可利用 `aclrtIpcMemGetExportKey` / `aclrtIpcMemImportByKey` + 无原子标志位握手实现兼容 `NPUGraph` 的单核 P2P 归约+融合，或通过 `dlopen("liblcal.so")` 直调 LCCL 并在大张量时回落 HCCL。
4. **Host CPU C++/SIMD 扩展编写要点**：
   - 面向多核 ARM64 的高频前处理（如 Base64 解码、并行解压或图像缩放）可用 `cpp_extension` 配合目标架构 SIMD 指令编译，使用缓存行对齐原子变量的无锁条带波前并行替代全局行屏障，并与硬件解码器同机实测择优。
