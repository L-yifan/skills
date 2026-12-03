# 01 — 环境探测、并行拓扑、Worker 下沉与 S1 宿主机瘦身

> 原则：在执行架构或参数决策前，先实测容器/裸机资源与框架源码；所有缓存、并发与 IPC 配置均按探测结果动态适配。

## 1. 环境与资源先探
开工前在同一运行环境中采集真实基线事实：
- **存储与内存上限**：检查 `df -h` 磁盘空间、`/dev/shm` 可用容量（建议用 `os.statvfs("/dev/shm")` 动态探测；若容器 `/dev/shm` 较小如 64 MiB，必须动态缩容 SHM 环形缓冲与框架 `ShmRingBuffer` 分块上限以防 `SIGBUS`）、cgroup 内存上限（`memory.max`）。
- **NPU 与互联拓扑**：运行 `npu-smi info` 与 `npu-smi info -t topo` 确认设备型号、单卡可用显存、卡间互联（HCCS/PCIe/RoCE）与逻辑卡映射。
- **宿主与工具链**：用 `uname -m` 识别宿主架构（如 `aarch64` / `x86_64`）；探测 `cmake`、`g++`、`$ASCEND_HOME_PATH`（定位 `ascendc.cmake`）、系统 `libjpeg`/`cv2` 与算子目录写权限；直接检索当前环境已安装的 `vllm` / `vllm_ascend` 源码核实真实算子与调度实现。

## 2. 存储与依赖防线
- **缓存定向大容量数据盘**：将 `VLLM_CACHE_ROOT`、`TRITON_CACHE_DIR`、`ASCEND_CACHE_PATH`、`TORCH_EXTENSIONS_DIR`、`ASCEND_PROCESS_LOG_PATH` 全部指向大容量可写数据盘，防止写满根分区。
- **依赖保护**：补充辅助 CLI 工具时使用 `--no-deps`（按需指定 PyPI 镜像源），避免覆盖容器原生 PyTorch / `torch_npu` / CANN 依赖栈。

## 3. 并行策略与 DP 启动纪律
- **并行选型（DP / TP / EP）**：综合“单卡可用显存 vs 模型权重+激活峰值”、“卡间互联拓扑”、“`/dev/shm` 与多进程 MQ 开销”、“S1 单并发延迟 vs S2 高并发吞吐”进行决策，并在同机控变量对比后定型。
- **DP 错峰拉起**：多实例 DP 启动时，错峰间隔需覆盖单实例权重 `mmap` 加载窗口，避免冷启瞬时 `PSS` 叠加触碰容器 cgroup 内存上限；同时为各实例隔离独立缓存与日志目录，配合异步最少在途请求路由。

## 4. Worker 侧小头融合与进程洁净
- **小头下沉与词表压缩**：对仅返回少维分类/决策概率的任务，将推理 Head 与词表投影下沉至 Worker 内部（如 Hook `EmbeddingPoolerHead` / `TokenEmbeddingPoolerHead`），按需切片并压缩为 `[num_options]` 概率向量回传，大幅降低跨进程 IPC 与 API 进程 CPU/NPU 开销。
- **设备端行缓存淘汰**：对大词表行切片做设备端缓存时，采用 `OrderedDict` LRU 逐条淘汰，且务必在淘汰发生前完成当前请求输出张量的拼装，防止高并发下键缺失。
- **`sitecustomize.py` 进程门控**：通过 `PYTHONPATH` 注入启动钩子时，使用独立环境变量门控使其**仅作用于推理 Worker 进程**，保持前置 API/路由进程轻量纯净。

## 5. S1 宿主机 Web / IPC / GIL 瘦身
当 S1（`c=1`）下调度、HTTP 序列化或跨进程通信占比较高时：
- **轻量协议栈**：在标准路由契约外提供 Raw ASGI 入口，配合 `uvloop`、`httptools`、`TCP_NODELAY`、`orjson`/`msgspec` 与 off-loop 预处理线程池，跳过冗余框架校验。
- **消除 IPC 与二进制 UDS**：单机单实例可实测 `VLLM_ENABLE_V1_MULTIPROCESSING=0`（`inproc` 模式）消除 ZMQ 开销（需保留兜底分支以兼容非标准模态请求）；跨进程则使用紧凑二进制帧头 + `array.array` 复用 UDS，小包跳过 `drain()`。
- **静态零拷贝缓冲**：预分配固定形状 NPU 输入张量与双槽 `pin_memory=True` 宿主缓冲，通过 NumPy 视图原地写入后发起单次 `non_blocking=True` H2D 拷贝；对 M-RoPE 等位置张量按实际调度 token 数切片后再拷贝。
- **GIL 与页缓存调优**：适当缩短 `sys.setswitchinterval`；多进程自旋等待（如 `SpinCondition.wait`）若因 `os.sched_yield()` 引发 GIL 饿死，改用极短 `time.sleep`；权重加载完成后可调用 `POSIX_FADV_DONTNEED` 释放页缓存压力。

## 6. 代价感知动态组批与混合路由
- **零 S1 代价自适应静默窗**：实时追踪在途与预处理中请求数——空闲单并发时等待时间为 `0 ms` 直接放行；检测到并发或连续波次到达时，等待同批预处理完成且到达流保持短暂静默（`quiet_ms` + 最大等待上限），将批次大小透传给引擎并在 `process_input_sockets` 中原子抽取整批请求，防止引擎抢跑触发 `n=1` 步进。
- **有界 2D 代价组批**：对异构多模态负载，同时以视觉 patch 上限与文本 token 上限约束组批；队首重请求超预算时允许让行一次给轻量批并标记 `bypassed`，下轮提权为 `priority` 防止饥饿。
- **混合 ViT 路由**：单张中小分辨率图像在各 rank 本地独立编码以省去 AllGather；多图并发按图分片至各 rank 并行编码；超大图/超长序列按需回退 Eager（TP/DP 切换需加并发保护与 fail-closed 回退）。

## 7. 可选：跨端远端容器协同
- 直接在目标 Linux 裸机或容器内作业时跳过本节。
- 若需从本地编辑机操作远端容器，遵循 [ascend-container-ssh](../../ascend-container-ssh/SKILL.md) 使用单条常驻 SSH 复用隧道（同目录下的 [ssh_mux.py](../scripts/ssh_mux.py) 保留以兼容既有会话），`.sh` 脚本配合 `.gitattributes`（`eol=lf`）与 `+x` 权限保持纯 LF 卫生。
