---
name: ascend-vllm-tuning
description: >-
  Device- and server-agnostic methodology for serving, profiling, and tuning LLM,
  VLM, MoE, or linear/sparse-attention models on any Ascend NPU with vLLM-Ascend.
  Activate when optimizing S1 latency or S2 throughput, calibrating empirical Roofline
  ceilings, aligning VLM parity, capturing NPUGraph/ACLGraph decode, triaging CANN
  or AiCPU fallbacks, or writing Ascend C/C++ kernels and L2 runtime patches.
---

# Ascend vLLM 推理适配与调优通用方法论

> **适用范围与硬性原则**：适用于任意昇腾 NPU（单卡/多卡/多机、裸机或容器、ARM64/x86_64 宿主）上的 vLLM-Ascend 推理服务。**严禁硬编码芯片型号、算力/UB/核数规格、CANN 版本、宿主机架构或特定平台配额**；一切参数以当前环境实测与源码探查为准。
>
> **与 `inference-opt` 的松耦合协作**：本技能可独立使用；若同一会话中同时启用了 `inference-opt`（尤其是 Factory 模式），外层实验分支、停滞看门狗、反作弊审计、`Gate-1/Gate-2` 回测与 `04_memory/` 实验台账均以 `inference-opt` 为唯一真值（停用 `WORK_LOG.md`），本技能自动让渡主控权，仅作为按需查阅的 6 张昇腾 + vLLM 实战参考卡，并继续提供 `06` 号卡中的三层数值验证（Parity Tier 1/2/3）。

## 1. 按需加载路由表（Progressive Disclosure）

根据当前阶段或观测到的瓶颈，**仅加载对应的参考卡**：

| 阶段 / 症状 / 调优目标 | 加载参考卡 |
|---|---|
| 开工环境探测、`/dev/shm` 与 cgroup 防线、DP/TP 并行、Worker 小头下沉、S1 宿主机 Web/IPC/GIL 瘦身、代价感知组批 | [01 — 环境、拓扑与服务架构](references/01-env-and-serving-architecture.md) |
| 模型架构核验、Day-1 原生余弦快检、VLM 视觉双向掩码/预处理对齐、模板/JSONL 契约、CPU/SIMD 图像解码与 SHM 环 | [02 — 多模态与 VLM 对齐](references/02-multimodal-and-vlm-parity.md) |
| `NPUGraph`/`ACLGraph` 捕获与去冷重放、Decode 静态 `pos_buf`/`index_copy_`、长上下文 $O(1)$ 缓存、HCCL AIV/LCCL/SP、`FRACTAL_NZ` | [03 — 图捕获、Decode 与通信](references/03-graph-decode-and-comm.md) |
| 出现 **10×–2000× 异常慢点**、AiCPU 静默回退（`bool.scatter_`、`int64 argsort`）、`MC2`/`RoPE`/`torchair` 报错、`_version` 或数值异常 | [04 — CANN 排雷与 AiCPU 诊断](references/04-cann-pitfalls-and-aicpu-triage.md) |
| `torch_npu.profiler` 算子热点拆解、`sys.meta_path` 惰性 L2 补丁、Ascend C 构建桥接、32B `UbAlloc`、零 `PIPE_ALL`、Split-K、AIV vs Cube | [05 — 算子剖析与 Ascend C 内核](references/05-ascendc-kernels-and-l2-patches.md) |
| 单卡实测 Roofline（`GEMM_peak` / `STREAM_bw` / `SOL%`）、S1/S2 拆分门禁、双点噪声门控、三层验证、`WORK_LOG.md`、可选交付自检 | [06 — Roofline、验证与实验纪律](references/06-roofline-verification-and-delivery.md) |
| **仅跨端场景**：从本地编辑机连接远端容器执行命令与同步文件（裸机/直连容器跳过） | [ascend-container-ssh](../ascend-container-ssh/SKILL.md)（兼容旧会话见 [ssh_mux.py](scripts/ssh_mux.py)） |

## 2. 四步执行闭环

1. **Step 1 — 探测、标定与基线对齐**（见 `01`、`02`、`06`）
   - 实查磁盘、`/dev/shm`、cgroup、NPU 拓扑、`uname -m`、`vllm`/`vllm_ascend` 源码，将所有缓存定向大容量数据盘；执行单卡 10 秒 Roofline 微基准实测 `GEMM_peak` 与 `STREAM_bw`。
   - 冻结零优化参考基线，并完成单条纯文本 + 单条多图样本与原生 `transformers` 的 Day-1 余弦快检。
   - **完成判据**：环境/源码探查记录完整、单卡 Roofline 已量化、基线数据已冻结、Day-1 余弦 `>= 0.999`。

2. **Step 2 — S1/S2 分拆剖析定位**（见 `03`、`05`、`06`）
   - 分别剖析单并发延迟（S1 端到端分段打点）与高并发吞吐（S2 `torch_npu.profiler` 算子聚合），对照实测 Roofline 识别主瓶颈（宿主机/IPC、图调度、通信、或非 MatMul 算子）。
   - **完成判据**：有实测分段占比或算子耗时排名支撑当前 Top 1 瓶颈，无无据猜测。

3. **Step 3 — 单变量控变量迭代与防复踩**（见 `04`、`05`、`06`）
   - 每次仅推进单个假设，所有运行时补丁保留环境变量一键回退开关（kill-switch；**基准评测期必须锁死开启态且 fail loudly，严禁在测试输入上静默回退掩盖缺陷**），并按补丁标识隔离 `VLLM_CACHE_ROOT` / `ASCEND_CACHE_PATH`。
   - 每轮通过 Tier 1/2 数值门禁与同容器双点控变量 A/B 实测；收益保留、回退立即回滚，并在 `WORK_LOG.md` 同步记录成功结果与**已否决死胡同（Rejected Dead Ends）**。
   - **完成判据**：每轮改动均有 `WORK_LOG.md` 记录、数值门禁全过且相比基线无退化。

4. **Step 4 — 全量回归与按需收口**（见 `06`）
   - 在真实负载与全量评测集完成 Tier 3 回归（含自回归 Token-Forcing `k3_kl` 或长上下文召回）；若任务有特定平台/评测交付要求，再执行 `06` 号卡末尾的可选交付封板自检。
   - **完成判据**：Tier 3 全量指标在退化红线内，所有回退开关与复现入口验证可用。
