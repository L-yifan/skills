# Ascend vLLM 跨模型可迁移工程优化参考

> 本文档提炼适用于 Ascend NPU 上 vLLM / vLLM-Ascend 推理服务的可复用工程模式（涵盖触发条件、实现方法与注意事项），不含特定模型、镜像版本或容器配额硬编码。

---

## 1. 多模态 CPU 图像解码与预处理加速

### 1.1 轻量级前端解码与框架输入旁路
- **触发条件**：CPU 图像解码或 `InputProcessor` / HF Processor 成为请求排队或端到端延迟瓶颈，且暂不引入自研 C++ 解码库。
- **实现方法**：
  1. **解码线程池隔离**：建立独立线程执行解码，JPEG 使用单线程模式（`cv2.setNumThreads(1)`）配合 `cv2.imdecode` + `cv2.split` 转 CHW `uint8`，PNG 使用 `torchvision.io.decode_image(..., RGB)`，异常格式兜底 PIL。
  2. **前后端线程配额分离**：推理 Worker 进程保持 `OMP_NUM_THREADS=1`、`GOMP_SPINCOUNT=0`、`OMP_WAIT_POLICY=PASSIVE` 避免核间争抢；前端服务进程显式恢复多线程（如 `torch.set_num_threads`）用于并行图像前处理。
  3. **直通引擎请求或预处理张量**：前端直接构造 `EngineCoreRequest` 与 `MultiModalFeatureSpec`（将轻量化元信息如 `image_hw` 标为 `keep_on_cpu=True`）绕过 `InputProcessor`；或在 Worker 侧封装图像解析与 HF Processor 入口，对已提取的 `pixel_values`/`grid_thw` 张量直接透传。
- **注意事项**：绕过 HF Processor 前必须与原生输出做逐像素/逐字节一致性校验。

### 1.2 高吞吐 SIMD/C++ 图像解码与 SHM 零拷贝传输
- **触发条件**：大尺寸 PNG/Base64 输入密集、多并发下 Python/OpenCV 仍打满前端 CPU，或跨进程像素序列化开销显著。
- **实现方法**：
  1. **零拷贝扫描与单遍 Base64 哈希**：使用 SIMD `memchr` 快速定位 `data:image` URI，亚微秒级解析 PNG IHDR / JPEG SOF 尺寸；用 NEON 指令在无 GIL 单遍遍历中完成 Base64 解码与 64-bit 内容哈希。
  2. **大 PNG 并行解压与波前反滤波**：对大尺寸 IDAT 探测动态 Huffman（`btype=2`）块边界并投递至线程池投机解压，用位图追踪跨块反向引用并用 `adler32_combine` 合并校验；反滤波按行条带使用缓存行对齐原子变量实现无全局屏障的对角波前并行，再衔接 NEON 多线程双三次缩放。
  3. **JPEG 复用与 SHM 环形缓冲**：通过 `dlopen` 复用容器内系统 `libjpeg`；路由与 Worker 间通过 `/dev/shm` 环形缓冲传递解码后像素，启动时调用 `os.statvfs("/dev/shm")` 探测可用空间并在受限容器内自动缩容环大小。
- **注意事项**：
  - 同机实测对比后再决定是否使用硬件解码——在 ARM64 多核宿主机上，NEON 并行 PNG 解码通常显著快于硬件 DVPP PNGD。
  - 小共享内存容器（如 `64 MiB` `/dev/shm`）必须动态限制 SHM 环与框架 `ShmRingBuffer` 分块上限，否则会触发 `SIGBUS`。

---

## 2. 自定义 C++ / Ascend C 算子编写与容器内 JIT 热加载

- 本主题的完整构建链路（两阶段 CMake + `cpp_extension.load`）、`SetCustomHandler` 零张量泄漏异步派发、片上 UB 双缓冲、`KERNEL_TYPE_AIV_ONLY` 纯向量编译、精度对齐及非 root 回退不变式，已统一收口至 [算子剖析与自定义内核参考 — 第 3 节](operator-profiling.md#3-自定义-c--ascend-c-算子编写与容器内-jit-热挂不变式)。

---

## 3. 单并发低延迟（S1）与宿主机/IPC/图开销消除

### 3.0 S1/S2 拆分剖析与 Host CPU/GIL 定位前置
- **触发条件**：优化进入平台期，或 S2 高并发已吃满 NPU 算力但 S1 单并发延迟仍显著高于理论计算下限。
- **实现方法**：
  1. **端到端分阶段打点**：在 `c=1` 下分别测量 Web/HTTP 解析、图像解码/预处理、IPC/队列、调度/GIL、H2D、Graph/Kernel 与 D2H 各段耗时；只要 `NPU 纯计算时间 < S1 P95 × 70%`，严禁判定已达硬件上限，必须优先削减非计算段耗时或切换低延迟拓扑。
  2. **Host CPU/GIL 剖析**：当请求在 Python 层出现莫名排队或抖动时，使用 `py-spy` 或阶段打点排查 GIL 争抢、多进程自旋等待（`os.sched_yield`）及后端线程数过载。

### 3.1 宿主机 Web、IPC 与进程模型瘦身
- **触发条件**：单并发 `c=1` 下，框架调度、HTTP 序列化与跨进程通信耗时占比过高。
- **实现方法**：
  1. **轻量协议栈**：在标准路由契约外提供 Raw ASGI 入口，配合 `uvloop`、`httptools`、`TCP_NODELAY`、`orjson`/`msgspec` 与 off-loop 预处理线程池，跳过 FastAPI/Pydantic 验证开销。
  2. **IPC 消除与二进制 UDS**：单机单实例可设置 `VLLM_ENABLE_V1_MULTIPROCESSING=0` 启用进程内（`inproc`）模式消除 ZMQ；若需跨进程通信，采用紧凑二进制帧头 + `array.array` 复用 UDS，小包跳过 `drain()`。
  3. **静态零拷贝缓冲**：预分配固定形状的 NPU 输入张量与双槽 `pin_memory=True` 宿主缓冲，通过 NumPy 视图原地写入后发起单次 `non_blocking=True` H2D 拷贝；对 M-RoPE 等位置张量按实际调度 token 数切片后再拷贝。
  4. **GIL 与页缓存调优**：适当缩短 `sys.setswitchinterval`；多进程自旋等待（如 `SpinCondition.wait`）若因 `os.sched_yield()` 引发 GIL 饿死，改用极短 `time.sleep`；权重加载后调用 `POSIX_FADV_DONTNEED` 释放页缓存压力。
- **注意事项**：使用独立 `inproc` 直通 Runner 跳过 `LLMEngine.step()` 时，需保留小显存兜底引擎或完整回退分支以兼容非标准模态请求。

### 3.2 Monolithic `NPUGraph`、内存布局与通信重叠
- **触发条件**：序列长度可控或可按 Cube 对齐分桶，且图捕获命中率高。
- **实现方法**：
  1. **整图捕获与冷重放消除**：使用单张无切分 `FULL` `NPUGraph` 按 Cube 对齐网格自上而下共享同一 `graph_pool_handle()` 捕获；**捕获完成后立即执行一次 `g.replay(); torch.npu.synchronize()`**，消除 CANN 首次重放的冷编译/初始化尖刺；服务 `/health` 就绪前完成全桶预热。
  2. **图内通信后端动态切换**：由于小张量下 LCCL 占优而图内较大矩阵乘后 HCCL 更优，根据 `torch.npu.is_current_stream_capturing()` 状态动态收紧 LCCL 的最大字节阈值。
  3. **选择性 `FRACTAL_NZ`**：仅对大尺寸线性投影层（如 `gate_up_proj`、`down_proj`、`qkv_proj`）转换为 `FRACTAL_NZ`（format 29），保留 `out_proj`/`o_proj` 及带 bias 的 ViT/Head 线性层为 ND。
  4. **真序列并行（SP）与持久 Scratch 池**：长序列下按模块实测拐点启用“异步 AllGather/P2P（`dist.batch_isend_irecv`）+ 本地计算重叠 + `npu_mm_reduce_scatter_base(..., comm_mode="aiv")`”，并预分配持久化 scratch 张量池消除 `NPUCachingAllocator` 碎片。
- **注意事项**：图捕获分桶应同机实测，避开特定硬件 Cube 分块效率低下的尺寸悬崖。

---

## 4. 代价感知动态组批与多副本路由

### 4.1 零 S1 代价的自适应静默窗攒批
- **触发条件**：同一服务需同时兼顾极低 `c=1` 延迟与高并发批量吞吐。
- **实现方法**：
  1. **空闲直通**：实时追踪在途请求数与预处理中请求数；当处于单并发空闲态时，攒批等待时间为 `0 ms`，直接放行。
  2. **并发静默窗与原子抽队列**：检测到并发或近期多波次到达时，等待同批预处理完成且到达流保持短暂静默（设定 `quiet_ms` 与最大等待上限），将批次大小透传给引擎层（如通过 `extra_kwargs`），并在 `process_input_sockets` 中一次性原子抽取整批请求，防止引擎抢跑触发 `n=1` 步进。
- **注意事项**：若同时存在 `TP`（低 S1 延迟）与 `DP`（高吞吐）双路径切换，路由切换须加并发保护与 fail-closed 回退机制。

### 4.2 有界 2D 代价组批与混合并行路由
- **触发条件**：多模态请求同时包含异构图像 patch 数与文本 token 数，易引发单批显存峰值或队头阻塞。
- **实现方法**：
  1. **双维度预算组批**：同时以视觉 patch 目标/上限与文本 token 目标/上限约束组批。当队首重请求超出目标预算时允许其让行一次给轻量批并标记 `bypassed`；下一轮调度将 `bypassed` 或等待超时的请求提权为 `priority`，防止饥饿。
  2. **混合 ViT 路由**：单张中小分辨率图像在各 TP rank 本地独立编码，省去跨卡 AllGather；多图并发则按图分片至各 rank 并行编码，超大图/超长序列回退 Eager 避免图捕获退化。
- **注意事项**：选择 `DP` vs `TP` 前须核验单卡显存是否足以容纳全量 BF16 权重及多图峰值激活，避免盲目启用 `DP` 导致 `c=1` 退化或高并发 OOM。

---

## 5. VLM 视觉塔与 HF 一致性对齐清单

移植或加速任意视觉-语言模型（VLM）时，**先执行 Day-1 原生参考单样本余弦快检**（取单条纯文本 + 单条多图样本对比原生 `transformers` 末层 hidden cosine 与 logits max diff；一旦 cosine `< 0.999`，立即按以下顺序逐项排查）：

1. **视觉块双向注意力掩码（最高优先级）**：
   - 检查模型配置是否存在视觉双向注意力语义（如 `use_bidirectional_attention == "vision"`）。
   - 核查框架是否在全注意力层意外清除了图像区间标记（`mm_prefix_range`），确保**滑动窗口层与全注意力层**均对每个图像 `[start, finish]` 区间解除因果遮罩。
2. **动态掩码下的 Prefill 与图模式门控**：
   - 当注意力掩码随请求内图像区间动态变化时，关闭 `enable_chunked_prefill` 保证图像块完整 Prefill，并在包含编码器输入的步进中强制关闭静态图捕获（Eager）。
3. **图像缩放、色彩与归一化逐比特对齐**：
   - 对比原生 HF `ImageProcessor`，核查 `RGB` 转换、双三次插值算法（特别是 `uint8` + `antialias=True` 算术行为）、纵横比网格取整规则及 `rescale_factor` / `do_normalize` / `mean` / `std`。
4. **Patch 排列、位置 ID 与交错模板**：
   - 核查 `HWC` 与 `CHW` 排列约定、`image_position_ids` 坐标顺序与填充哨兵值；确认对话模板严格保留原始多模态交错顺序与分辨率，且在对齐测试期禁用 prefix caching 与 multimodal processor cache。
5. **ViT 性能与数值兼得优化**：
   - 在 CPU 侧计算 `seq_lens` 消除 `cu_seqlens` D2H 同步；按 `(t, h, w)` 缓存 RoPE 位置编码；以原生 `head_dim` 调用 `npu_rotary_mul` 与融合注意力避免零填充；TP 下 `RowParallel` bias 仅在 `tp_rank == 0` 累加；按总 patch 数分段路由最适合的融合注意力内核。
