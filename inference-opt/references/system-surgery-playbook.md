# System and Framework Surgery Playbook

Hardware- and engine-agnostic reference for `L1_SWEEP`, Branch 2, and Branch 4 (L2/L4) of `inference-opt`.

> **Companion pointer (Ascend + vLLM)**: When `ascend-vllm-tuning` is installed on Ascend NPU / vLLM-Ascend, consult its cards `01` (env/IPC/GIL/small-head/batching), `02` (VLM parity & image decode), `03` (`NPUGraph`/`ACLGraph`, static decode buffers, HCCL/LCCL/SP), `04` (CANN/AiCPU & graph-cache triage), `05` (`torch_npu.profiler`, `sys.meta_path` L2 patches), and `06` (10s empirical Roofline & S1/S2 split profiling + `py-spy`).

## 1. `L1_SWEEP`: Structured Sweep & Reverse Ablation

Run one structured sweep over core launch/runtime flags into `04_memory/results.csv`, then **individually disable each "recommended by default" engine/vendor flag** (weight repacking, chunked prefill, piecewise graph capture, background telemetry, aggressive memory toggles) on the real workload. Log any confirmed performance inversion with a minimal reproducer in `04_memory/LEDGER.md` (Vendor Pitfalls), then lock `L1` and set `phase: STRUCTURAL`.

## 2. S1/S2 Split Profiling, Empirical SoL & Dark-Time Attribution

- **Split concurrency tiers**: Profile low-concurrency latency (**S1**) and high-concurrency throughput (**S2**) separately; high S2 utilization never proves S1 is hardware-bound.
- **Empirical Roofline & Duty Cycle**:
  - `Decode_SoL = (Active_Weight_Bytes + KV_Cache_Bytes) / Empirical_HBM_BW` (exclude lookup-only embeddings).
  - `Prefill_SoL = Active_Linear_FLOPs / Empirical_Compute_Peak` (measured via short GEMM microbenchmark).
  - `device_duty_cycle = Active_Device_Compute_Time / End_to_End_Wall_Clock_Time` (per tier).
- **Separate-pass unified trace & dark time**: Capture Host dispatch/stage profiling (`py-spy`, `cProfile`, C++ timers) + Device stream traces in an **un-timed pass**. Whenever *dark time* enters Top-3 or exceeds the active phase floor, instrument stage boundaries (`perf_counter`, `py-spy`, queue timestamps) and re-diagnose before proposing compute edits. Aggregate repeated tiny kernels by semantic stage or `(op_type, caller_module)` so fragmented micro-ops surface in Top-3.

## 3. Anti-Consensus L2 & L4 Decision Gates

- **L2 before L3**: When the target tier's `device_duty_cycle` shows large idle/bubble share or bubbles/non-core modules dominate Top-3, read the installed engine/model source alongside the trace and hunt five high-leverage drags before writing custom kernels:
  1. Implicit Host–Device syncs (`.item()`, `.cpu()`, `.nonzero()`, dynamic control flow, unpinned H2D).
  2. Eager dispatch, Python glue, GIL contention, or heavy HTTP/JSON/IPC serialization (capture static graphs with post-capture replay warmup; trim serialization/IPC).
  3. Hidden `.contiguous()`, redundant casts, or variable KV-slice copies (pass physical strides and actual lengths directly).
  4. Blocking pre/post-processing, tokenization, sampling, custom heads, or naive queueing (overlap async Host work with device stream; sink small heads before IPC).
  5. Unfused calls where native fused/OOT library ops already exist.
  Keep engine edits in clean `02_submission/patches/` diffs or overlay modules (`PYTHONPATH` / `sys.meta_path`), never untracked `site-packages`.
- **L4 Pareto check**: Before micro-optimizing kernels, verify workload-to-architecture fit against S1 vs. S2 scoring weights (prefix reuse -> caching; low-batch memory-bound decode -> quantization/speculative/KV compression; memory fragmentation -> paged/continuous batching; multi-device comm hotspots -> fine-grained comm–compute overlap; S1 vs. S2 conflict -> DP/TP/PP/EP rebalancing or PD disaggregation).
