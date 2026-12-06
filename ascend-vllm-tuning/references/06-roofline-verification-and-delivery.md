# 06 — 实测 Roofline 标定、S1/S2 剖析、三层验证与实验纪律

> 适用场景：开机建立当前硬件天花板标尺、分拆剖析 S1/S2 瓶颈、设计三层数值验收与漂移归因、维护实验日志，以及（按需）执行交付封板核查。

## 1. 单卡实测 Roofline 标定（拒绝硬编码规格）
任何优化启动前，在当前目标容器内先用 10 秒微基准实测本卡真实物理天花板，作为后续评估瓶颈与停机线（SOL%）的唯一客观依据：
```python
import time, torch, torch_npu  # 建议 pre-warm 后计时
dev = torch.device("npu:0"); dtype = torch.bfloat16
a = torch.randn(4096, 4096, device=dev, dtype=dtype)
b = torch.randn(4096, 4096, device=dev, dtype=dtype)
x = torch.randn(64 * 1024 * 1024, device=dev, dtype=dtype)  # ~128 MiB
y = torch.empty_like(x)
for _ in range(5): _ = a @ b; y.copy_(x)
torch.npu.synchronize()

t0 = time.perf_counter()
for _ in range(30): _ = a @ b
torch.npu.synchronize()
gemm_tfs = (2 * 4096**3 * 30) / (time.perf_counter() - t0) / 1e12

t0 = time.perf_counter()
for _ in range(30): y.copy_(x)
torch.npu.synchronize()
stream_gbs = (2 * x.numel() * x.element_size() * 30) / (time.perf_counter() - t0) / 1e9
ridge = gemm_tfs * 1000.0 / stream_gbs
print(f"GEMM_peak={gemm_tfs:.1f} TF/s, STREAM_bw={stream_gbs:.1f} GB/s, Ridge={ridge:.1f} FLOP/B")
```
- **诚实 MFU / MBU 口径**：计算参数量时**严格剔除查表型 Embedding**（如 `wte`、`value_embeds`、PLE），仅计真实 MatMul / 激活线性参数 `N_active_linear`（Decode 每 token FLOPs = `2 * N_active_linear`）。
- **停机判据**：以实测 `GEMM_peak` 与 `STREAM_bw` 为分母计算 `SOL%`（实测达成率）——若已逼近实测屋顶线（如 `> 85%–90%`），应转攻算法/图级冗余而非死磕微算子。

## 2. S1/S2 拆分剖析与双点噪声门控
1. **控制变量与双点门控**：先冻结零优化参考基线，每次仅推进单个变量。A/B 压测**前后双点**均须探活当前分配的**所有 NPU rank** 对称性与宿主机延迟门限（命中噪声波动时等待恢复或复测）。**所有结论必须基于同容器控变量 A/B 实测**，严禁跨机跨环境直接对比绝对延迟或照搬线程/布局参数。
2. **S1 与 S2 拆分剖析硬门禁**：单并发延迟（S1）与高并发吞吐（S2）必须分别剖析——不得以 S2 打满 NPU 算力误判 S1 已达硬件上限。对 S1 做端到端分段打点（Web/IPC → 解码预处理 → 调度/GIL → H2D → Graph/Kernel → D2H）：只要 **`NPU 纯计算时间 < S1 P95 × 70%`**，须继续削减宿主机栈、图冷重放、预处理或通信拓扑开销，并配合 `py-spy` 排查 Host CPU/GIL 热点。
3. **高并发吞吐断崖归因**：遇到特定并发挡位吞吐突然断崖时，优先抽查该并发窗口覆盖的数据集样本长度分布，再排查引擎调度或 KV 抢占。

## 3. 三层数值验证与漂移归因
1. **Tier 1 — 算子级黄金参考（FP32）**：每个自定义算子对比简易 CPU/NPU FP32 数学参考，覆盖边界形状（短/长序列、尾块、Split-K vs 非 Split-K）；目标 BF16 `cos_sim > 0.9995`、`rel_L2 < 5e-3`（FP32 任务 `rel_L2 < 1e-5`）。
2. **Tier 2 — 基线快检与双路漂移归因**：校验协议输出格式与参考用例 `Argmax`/隐藏态余弦一致。当融合算子相对未融合 BF16 基线出现概率漂移时，同时构造 `CPU FP32` 精确参考与 `NPU BF16` 参考做双路比对——先区分“真实计算 bug”与“融合减少中间 BF16 舍入误差带来的正向精度改善”，勿凭窄概率容差误杀高精度融合算子。
3. **Tier 3 — 端到端真实负载回归**：
   - **全量评测集对比**：对比冻结基线确保核心质量指标严守退化红线以内。
   - **自回归 / 长生成（含 RL Rollout）**：执行 **Token-Forcing Logprob Parity**，对比同轨迹下的 `abs_p50/p95/p99`、`max_abs`、`k3_kl` 并确保 `nonfinite == 0`。
   - **长上下文场景**：验证真实长输入（如大海捞针）关键信息精确召回与贪心解码一致性。

## 4. 迭代日志与负样本防复踩（`WORK_LOG.md`）
单独使用本技能时，每轮优化在 `WORK_LOG.md` 记录一条结构化日志，并显式维护 **Rejected Dead Ends（已否决路径）**（若与 `inference-opt` 协同运行，则统一写入 `04_memory/results.csv`、`EXPERIMENT_LOG.md` 与 `DEAD_ENDS.md`，不再维护双份台账）：
```markdown
- **Round N | 假设**: <单变量改动>
  - **指标**: S1=<ms> | S2=<tok/s> | Peak HBM=<GiB> | SOL%=<%>
  - **门禁**: Tier1=<PASS/FAIL> | Tier2=<PASS/FAIL> | 结论=<Keep / Revert (原因)>
```

## 5. 可选：平台/评测交付封板自检（仅当任务有特定交付要求时启用）
- 若当前任务涉及特定评测框架（如 `EvalScope`）或社区/赛道交付物封板：
  1. 确认所有接口响应严格对照评测器 Schema 做运行期校验。
  2. 确认 `README.md` 顶部包含所需 YAML 标签头（如 `tags`、`hardware`、`license`），正文含环境准备、启动命令、可运行 Demo、完整复现步骤与截图预览。
  3. 校验所有 Markdown 相对路径无断链、CSV/截图/日志数据同源一致，并在保持服务就绪状态下完成提交物合规自检全绿。
