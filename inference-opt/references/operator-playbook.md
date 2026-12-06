# Custom Operator and Low-Corpus Playbook

Reference for Branch 4 (Implement Patch or Custom Operator) of `inference-opt` when developing custom kernels, novel mathematical layers, or operators across GPU (CUDA / Triton) or low-corpus stacks (e.g., Huawei Ascend CANN / Triton-Ascend / Ascend C).

> **Companion pointer (Ascend + vLLM)**: If `ascend-vllm-tuning` is installed and you are working on Ascend NPU / vLLM-Ascend, consult its cards `04` (CANN/AiCPU pitfall triage), `05` (Ascend C `CMakeLists.txt`, `UbAlloc`, zero-`PIPE_ALL`, Split-K, and L2 patches), and `06` (10-second empirical Roofline microbenchmark) for concrete code-level tactics.

## 1. Escalation Routing (Lowest Complexity First)

Select the simplest implementation tier capable of closing the measured bottleneck:

1. **Framework vectorization or graph fusion**: Reorder `torch` / `torch_npu` ops, remove implicit `.contiguous()` or redundant casts, or enable native fused ops.
2. **High-level DSL (`Triton` / `Triton-Ascend`)**: Preferred default for custom fused elementwise, normalization, softmax, or block-level reductions where compiler-managed SRAM and masking cut boilerplate and bug surface.
3. **Low-level kernel (`CUDA` / `Ascend C`)**: Escalate here only when needing explicit Tensor Core / Cube+Vector fusion, custom Shared Memory / UB double-buffering schedules, or hardware primitives unsupported by higher-level DSLs.

## 2. Math-First Parallelization (Before Touching Hardware Syntax)

Separate algorithmic parallelism from platform syntax. Map the operator onto one or more of the five canonical skeletons and complete algebraic rewrites first:

- **Elementwise (Map)**: Vectorized aligned loads/stores plus vertical fusion with neighboring ops to cut HBM round-trips.
- **Reduction**: Single-pass online algorithms (e.g., Online Softmax / Welford variance) combined with tree or vector reductions to eliminate multi-pass HBM reads.
- **Scan / Recurrence**: Exploit associativity for chunked parallel scans (intra-chunk matrix/vector form, inter-chunk state carry) to break sequential time dependencies.
- **Contraction (GEMM / Attention)**: Multi-level tiling maximizing matrix unit (Tensor Core / Cube) reuse and keeping accumulators in FP32.
- **Gather / Scatter / Routing**: Sort, group, or pack indices before compute to convert scattered memory access into coalesced block loads.

> **Effective work vs. hardware busyness**: High HBM bandwidth or compute utilization in a profiler does not prove a good kernel — split ops waste bandwidth on redundant intermediate round-trips, and over-padded tiles inflate compute busyness with zeros. Judge every kernel by wall-clock distance to the physical floor for the *minimum necessary* math and I/O.

## 3. Low-Corpus Grounding (Preventing API Hallucination)

When targeting low-corpus SDKs or fast-moving toolchains:

1. **Extract a local Rosetta Stone (`01_grounding/API_CHEATSHEET.md`)**: Inspect actual headers and samples installed in the container. Record exact signatures and dtype restrictions for six primitive groups: core/program ID, on-chip buffer allocation, global-to-local async copy, vector/matrix compute, pipe/barrier synchronization, and boundary masking.
2. **Anchor on one compiling reference**: Copy one minimal compiling operator of the same skeleton from local SDK samples into `01_grounding/ref_snippets/` to lock build scripts, include paths, macros, and launch conventions.
3. **Two-stage generation**: Design tiling, memory hierarchy, and pipeline overlap in a high-corpus prototype (math pseudocode or Triton) first; once verified on paper, perform a strict 1-to-1 translation using only primitives present in `API_CHEATSHEET.md` and `ref_snippets/`.

## 4. Paper Design Gate (Hardware Mapping)

Complete and verify these calculations in `DESIGN.md` before writing kernel code:

1. **Roofline and SoL bound**: Compute minimum necessary I/O bytes (`Min_IO_Bytes`) and FLOPs (`Min_FLOPs`) for the mathematical target. Measure `Empirical_HBM_BW` via a large L2-flushed device copy (accounting for read + write bytes), then set the Roofline *SoL* floor to `max(Min_FLOPs / Peak_Compute, Min_IO_Bytes / Empirical_HBM_BW)` and classify compute-bound vs. memory-bound.
2. **Explicit on-chip memory budget**: Verify that active buffers fit inside per-SM Shared Memory / Registers (GPU) or per-core Unified Buffer / L1 (Ascend). Only double-buffered I/O queues (e.g., Ascend `TQue` or GPU async staging buffers) multiply by `BUFFER_NUM`; compute-only temporary scratch buffers (e.g., Ascend `TBuf`) normally reuse a single slot:
   `BUFFER_NUM * (input_tiles + output_tiles) + scratch_fp32_tiles <= on_chip_capacity`
3. **Alignment, tail blocks, and stride contract**: Account for hardware vector alignment (GPU 128-bit/16B–128B coalescing; Ascend 32-byte alignment). Specify exact tail-block handling (masked loads, `DataCopyPad`, or padded staging) for prime/non-power-of-two shapes, and declare the input layout/stride contract so callers do not silently trigger costly `.contiguous()` copies.
4. **Core split and Host Tiling**: Specify grid/block partitioning (GPU SM occupancy) or AIC (Cube) vs. AIV (Vector) allocation (Ascend), load balancing across dynamic shapes, and Host-side tiling parameters so Device kernels avoid expensive runtime division or scalar branches while keeping Host tiling latency negligible on small shapes.
5. **Pipeline overlap**: Sketch the async copy-compute-store pipeline (`cp.async`/TMA -> Tensor/SIMT -> global store on GPU; `MTE2` -> `Vector`/`Cube` -> `MTE3` on Ascend) showing how `BUFFER_NUM >= 2` hides memory latency.

## 5. V1 Verification and Profiler-Driven Iteration

1. **Correctness V1 first**: Build a naive, unroll-free V1 kernel. Verify memory safety first (`compute-sanitizer` on CUDA; CPU twin debugging and `msSanitizer` on Ascend C) before optimizing.
2. **FP32 accumulation and two-way drift attribution**: Keep low-precision (BF16/FP16) reductions, exponentials, and norms accumulated in FP32 and compare against an FP32 Golden Reference. When a fused kernel diverges slightly from an unfused BF16 baseline, run two-way comparison against both `FP32 Golden` and `unfused BF16` to distinguish a genuine bug from a genuine accuracy improvement (fewer intermediate BF16 roundings).
3. **Single-bottleneck profiling loop (`ncu` / `msprof`)**: Parse the top stalled hardware pipe and apply one targeted change per experiment:

| Dominant Pipe / Symptom | Primary Hardware Meaning | Targeted Engineering Action |
| :--- | :--- | :--- |
| **Scalar / Control high** | Excessive Host/Device scalar loop control, address math, or register spill | Simplify indexing, hoist invariants to Host Tiling, replace dynamic slices with compile-time constants |
| **Memory Copy (`DRAM` / `MTE2` / `MTE3`) high** | HBM bandwidth bound or unaligned/fragmented transfers | Increase tile reuse, fuse adjacent ops, enforce aligned burst loads (32B Ascend / 128B GPU), deepen async pipeline |
| **On-chip Matrix Feed (`SMEM` / `MTE1` / `Fixpipe`) high** | Bank conflicts, L1-to-L0 matrix feed stall, or epilogue bottleneck | Pad shared memory against bank conflicts, tune K-tile residency, overlap L1->L0 transfer with matrix math, fuse epilogue |
| **Vector / SIMT high** | Vector compute bound or poor lane/warp utilization | Maximize vector width per instruction, eliminate redundant dtype casts, reduce warp divergence |
| **Matrix Unit (`Tensor Core` / `Cube`) low in matmul/attn** | Poor tiling, small occupancy, or AIC/AIV imbalance | Align tiles to native MMA/Cube fractal dimensions, rebalance occupancy or AIC:AIV ratio, consider Split-K on small batches |
| **High launch / Host tiling overhead** | CPU dispatch or Host tiling dominates small shapes | Capture static graph (`CUDA Graph` / `ACLGraph`), simplify Host tiling, or fuse sequential tiny kernels |
