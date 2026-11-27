---
name: ascend-vllm-tuning
description: >-
  Probe-first methodology and engineering invariants for adapting, serving, profiling,
  and tuning BF16 LLM or multimodal models on Ascend NPUs with vLLM-Ascend inside
  containerized environments. Activate when tuning NPU inference latency or throughput,
  diagnosing compile/graph failures, profiling NPU/Host bottlenecks, writing custom
  Ascend C/C++ kernels or L2 runtime patches, or aligning VLM parity.
---

# Ascend vLLM 推理适配与调优通用方法论

> 原则：**先探测实际环境与源码，再做架构与参数决策**；避免硬编码特定镜像版本、模型尺寸或容器配额假设。

## 一、环境探测与跨端协同（Environment-First）

1. **资源、工具链与源码实测前置**：
   - 开工前先实查磁盘挂载与可用空间（`df -h`）、共享内存（`/dev/shm`）、容器内存上限（cgroup `memory.max`）、NPU 拓扑及可用显存（`npu-smi info`），同步探测容器内编译与解码工具链（`cmake`、`g++`、`ascendc.cmake` 路径、系统 `libjpeg`/`cv2` 及自定义算子目录写权限），并直接检索容器内已安装的 `vllm` / `vllm_ascend` 源码确认真实的编译配置与算子实现。
   - **存储与依赖防线**：始终将模型/编译缓存（`VLLM_CACHE_ROOT`、`TRITON_CACHE_DIR`、`ASCEND_CACHE_PATH`、`TORCH_EXTENSIONS_DIR`、`ASCEND_PROCESS_LOG_PATH`）定向至大容量可写数据盘而非根分区；若需安装辅助 CLI 工具，使用国内 PyPI 镜像并加 **`--no-deps`**，防止覆盖容器原生 NPU 依赖栈。
   - **并行策略选择**：根据“模型权重显存 vs 单逻辑芯显存”、“`/dev/shm` 与多进程 MQ 需求”、“S1 延迟 vs S2 吞吐权衡”决定 `DP`（多实例 + 异步最少在途路由 + 错峰拉起 + 分卡缓存隔离）或 `TP`，并在同机对比确认无误后定型；**DP 多实例错峰间隔需覆盖单实例权重 `mmap` 加载窗口**，避免冷启瞬时 `PSS` 叠加触碰容器 cgroup 内存上限。
   - **Worker 侧小头融合与缓存淘汰纪律**：对仅返回少维分类/决策概率的任务，可将推理头（Head）计算及词表投影下沉至 Worker 内部（如 Hook `EmbeddingPoolerHead` 或 `TokenEmbeddingPoolerHead`）并按需压缩为 `[num_options]` 概率向量回传，大幅压缩跨进程 IPC 与 API 进程 CPU/NPU 开销；若通过 `PYTHONPATH` 注入 `sitecustomize.py`，须用独立环境变量门控使其**仅作用于推理 Worker 进程**，保持前置路由进程轻量纯净；若对大词表行切片做设备端缓存，采用 `OrderedDict` LRU 逐条淘汰并在淘汰前完成当前请求输出张量拼装，防止高并发键缺失。
2. **双端工程卫生**：
   - 本地编辑后通过持久通道同步至容器，保持 Web 终端简洁；`.sh` 脚本配合 `.gitattributes`（`eol=lf`）与 `pre-commit` 确保纯 LF 与 `+x` 权限。
   - **长连接单次登录复用**：遵循 [ascend-container-ssh](../ascend-container-ssh/SKILL.md) 使用单条常驻 SSH 复用隧道（`stage-cmd`、`daemon --pass-from-clipboard`、`exec --script-stdin/--script-file`、`put --lf`、`get-many`），避免每命令重连与 PowerShell 引号转义问题（[scripts/ssh_mux.py](scripts/ssh_mux.py) 保留以兼容现有在线会话）。
   - 复杂数据解析与结果对比逻辑沉淀为仓库内独立 `.py` 子命令；Windows 本地命令行统一使用 PowerShell 语法（`;` 分隔语句，`git grep` 检索）。

## 二、模型对齐、协议与图模式调优

1. **架构核验与 Day-1 原生参考对齐**：直接读取模型 `config.json` 与权重结构，确认任务形态（例如仅需末 token 特征时优先走 `pooling`/`embed` 路径跳过大词表投影；显式指定 `PoolingParams` 与防错切片，勿误取 `<bos>`）。优化启动前先用单条纯文本与单条多模态样本对比推理引擎与原生 `transformers` 参考的末层 hidden cosine 与 logits 最大误差；若 cosine `< 0.999`，优先排查框架层注意力掩码、视觉预处理或模板偏差，勿仅以引擎自身未优化基线作为唯一精度基准。
2. **输入、模板与评测契约**：
   - 若用字符串拼接替代原生 `apply_chat_template` 提速，必须在多种边界输入（含空 `state` 与非空 `state`、单图与多图）下做逐字节一致性校验，不匹配则自动回退原生模板。
   - 读取 JSONL 数据集按 `\n` 逐行读取（`for line in f:`），避免 `.splitlines()` 误切正文中的 `\u2028`/`\u2029`。
   - 所有接口响应严格对照官方评测器（`EvalScope`）Schema 做运行期校验。
3. **编译、调度与多模态编排**：
   - 开启全图编译或 Graph Capture 前，先读实际 `vllm_ascend` 图编译与队列约束，核查实际序列长度分布与默认捕获档位命中率——**纯 Prefill / 长上下文 Pooling 请求若命中率为 `0%`，开启 `PIECEWISE` 图捕获反而会拆碎子图并增加调度开销，而盲目放大 capture sizes 则可能因大批量向上 padding 浪费算力**；务必保留可一键回退的 Eager / Patch 环境变量开关。
   - 纯单步 Pooling 决策场景可按单变量实测关闭 `enable_chunked_prefill`（避免长请求切块削弱 `PrefillNoCache` 直通）、设置 `VLLM_NO_USAGE_STATS=1` 消除后台 `cpuinfo` 线程告警，并在 `1`（过低）与 `8`（高并发争用）之间实测 `OMP_NUM_THREADS` 甜点（如 `4`）。
   - 存在多图循环前向、首次请求冷编译尖刺或长尾极端图尺寸时，应使用覆盖典型文本长度与高分辨率多图（含中小并发）的启动期预热，避免首轮真实评测暴露冷编译抖动。

## 三、控制变量迭代、双层门禁与封板验收

1. **S1/S2 拆分剖析、实验纪律与双点噪声门控**：
   - 先冻结零优化 BF16 Golden 基线，每次仅推进单个变量；A/B 压测**前后双点**均须探活各逻辑芯片对称性（`W0` vs `W1`）与宿主机延迟门限（命中噪声波动时等待恢复或 `--retest-only` 复测），**所有优劣结论必须基于同容器控变量 A/B 实测**，切勿跨容器直接对比绝对延迟或跨模型直接照搬线程/布局参数。
   - **S1 与 S2 拆分剖析硬门禁**：单并发延迟（S1）与高并发吞吐（S2）必须分别剖析——不得以 S2 下 NPU 算力打满的结论误判 S1 已达硬件上限；对 S1 须做端到端分阶段打点（Web/IPC → 解码预处理 → 调度/GIL → H2D → Graph/Kernel → D2H），只要 `NPU 纯计算时间 < S1 P95 × 70%`，须继续优化宿主机栈、图首次重放冷罚、预处理或自适应拓扑，并同步排查 Host 侧 CPU/GIL 热点。
   - 遇到高并发挡位吞吐突然断崖时，优先抽查对应并发窗口覆盖的数据集样本长度分布，再排查引擎调度或 KV 抢占。
2. **双层验证门禁分离**：
   - **快检门禁**：校验协议格式与参考用例 `Argmax` 一致性（注意区分中间精度差异与逻辑 bug，切勿仅凭窄概率容差误杀高精度融合算子）。
   - **全量 L2 门禁**：以全量官方评测集对比 Golden，确保核心质量指标波动严守退化红线以内。
3. **算子剖析与内核编写**：进入 NPU 热点剖析、L2 运行时补丁或编写/热挂自定义 C++/Ascend C 算子时，加载 [算子剖析与自定义内核参考](references/operator-profiling.md)。
4. **封板前核查**：确认 `README.md` 顶部包含平台所需 YAML 标签头（`tags: [NPU, model-agent-tagged]`、`hardware: NPU`、`license`）且正文含环境准备、启动命令、可运行 Demo、完整复现步骤与截图预览；校验所有 Markdown 相对路径无断链、CSV/截图/日志同源一致，并在保持线上服务就绪下完成提交物合规自检全绿。
5. **推理系统全栈调优**：突破 S1 宿主机/IPC/图捕获开销、通信计算重叠、代价感知组批、多模态 CPU 解码或 VLM 视觉精度对齐时，加载 [推理系统全栈优化参考](references/transferable-optimizations.md)。
