# Custom Operator and Low-Corpus Playbook

Reference for Branch 4 (L3 custom kernels / low-corpus stacks) of `inference-opt`.

> **Companion pointer (Ascend + vLLM)**: When `ascend-vllm-tuning` is installed on Ascend NPU / vLLM-Ascend, consult its cards `04` (CANN/AiCPU pitfall triage), `05` (Ascend C `CMakeLists.txt`, `UbAlloc`, zero-`PIPE_ALL`, Split-K, L2 patches), and `06` (10s empirical Roofline microbenchmark).

## 1. Escalation Gate (Lowest Complexity First)

Clear L2 bubbles and *dark time* via [`system-surgery-playbook.md`](system-surgery-playbook.md) first; aggregate repeated micro-ops by stage/pattern so hotspots jointly entering Top-3 and clearing the active phase floor are targeted. Escalate strictly in order: missed native fused ops -> high-level DSL (`Triton` / compiler DSL) -> low-level kernel (`CUDA` / `Ascend C` / `C++`).

## 2. Low-Corpus Grounding (Preventing API Hallucination)

1. Extract `01_grounding/API_CHEATSHEET.md` directly from installed local headers across six primitive groups: core/program ID, on-chip alloc, async copy, vector/matrix compute, sync/barrier, and boundary mask.
2. Copy one compiling local sample into `01_grounding/ref_snippets/` to lock build flags, includes, and launch conventions.
3. Perform two-stage generation: design tiling and pipeline overlap in math pseudocode or a high-corpus prototype first, then translate 1-to-1 using only grounded primitives.

## 3. Pre-Code Paper Gate (Record in `EXP-NNN/CARD.md` Before Coding)

- **Effective work vs. busyness**: Judge every kernel by the empirical Roofline floor for *minimum necessary* math and I/O (`max(Min_FLOPs / Empirical_Compute_Peak, Min_IO_Bytes / Empirical_HBM_BW)`), never raw profiler utilization inflated by redundant HBM round-trips or padding.
- **Floating-point non-associativity**: Algebraic and parallel reduction rewrites change rounding and overflow; accumulate low-precision reductions in FP32 and verify numerical stability.
- **On-chip memory, alignment & stride contract**: Verify double-buffered I/O (`BUFFER_NUM >= 2`) plus scratch fits inside per-core SRAM/UB/registers with compiler headroom; specify alignment, odd/prime tail-block masking, and input stride contracts (zero hidden `.contiguous()`).
- **System & Graph Affinity Gate**: Prohibit dynamic device allocation or D2H sync inside the kernel, bound Workspace memory (no high-concurrency OOM), ensure multi-stream safety (zero unsynchronized shared global state), and verify smooth latency at `N` vs `N+1` (no performance cliff).

## 4. V1 Verification & Single-Bottleneck Loop

1. Build a naive unroll-free V1 kernel and run the memory sanitizer (`compute-sanitizer` / platform sanitizer) first.
2. Attach `[Attach on L3 Custom Op]` probes from [`anti-cheat-audit.md`](anti-cheat-audit.md) and verify FP32 Golden + two-way BF16 drift before tuning.
3. Profile the top stalled hardware pipe (`Scalar/control`, `DRAM/async copy`, `On-chip feed`, `Vector`, `Matrix`, or `Host tiling/launch`) and change one variable per experiment.
