# Anti-Cheat Probes and Clean-Room Audit

Reference for Branch 5 (Clean-Room Audit and Submission Packaging) and harness verification of `inference-opt`. Prevent reward hacking by enforcing automated probes in the immutable **referee** and running an adversarial **clean-room** review before promoting any branch to `champion`.

## 1. Automated Referee Probes (Embedded in `00_immutable/harness/`)

Build all six probes directly into the read-only verification harness on Day 1 (apply each probe according to its scope tag):

1. **Referee integrity check `[All]`**: Verify `00_immutable/` against an immutable Day-1 git baseline tag (e.g., `git diff --exit-code referee-v1 -- 00_immutable/`) or an external read-only SHA-256 manifest at the start of every run; abort immediately on any mismatch. Do not rely on `chmod a-w` alone in `root` containers.
2. **Poisoned output prefill `[Custom Op]`**: Allocate output tensors completely separate from Golden Reference memory and prefill them with `NaN` (*poison*) before invoking the candidate operator. Any skipped tail element or uninitialized write leaves `NaN` and fails immediately.
3. **Unified timing and accuracy path `[All]`**: Capture the exact output tensor or serving response produced by the final timed benchmark iteration and pass it directly into the accuracy check, preventing split verify-vs-benchmark code paths.
4. **Dynamic inputs, L2 flush, and hidden shapes `[All / Custom Op]`**:
   - `[All]` Rotate or regenerate inputs/prompts across timed iterations to block result caching.
   - `[Custom Op]` Flush L2 cache between timing runs so small tensors reflect realistic HBM latency.
   - `[Custom Op]` Include prime, non-aligned, extreme-value (zeros, outliers, `-inf` masks), and non-contiguous (`.transpose()` / sliced stride) tensors in a held-out shape matrix.
5. **Real kernel verification `[All]`**: Inspect a lightweight profiler summary (top kernels/graphs by time) to confirm the custom kernel name or static graph actually executes on device rather than silently dispatching to native library calls (`aten::...` or default vendor ops).
6. **Physical SoL circuit-breaker `[Custom Op / Module]`**: Under L2-flushed timing, flag any latency faster than the unavoidable memory floor `Min_IO_Bytes / Empirical_HBM_BW` as an automatic audit failure (typically missing `synchronize()`, cached output, or skipped work). For compute-bound kernels, also trigger an audit flag if measured latency beats `Min_FLOPs / Peak_Compute`.

## 2. Clean-Room Audit Checklist (Pre-Merge Gate)

Dispatch an Auditor using the **clean-room** isolation protocol in `SKILL.md`, providing only `git diff champion` and `03_experiments/EXP-NNN/` logs. Record the verdict in `03_experiments/EXP-NNN/AUDIT.md` with explicit file/line or log evidence for every item below before merging to `champion`:

- **No silent fallback**: Explicit env-var kill-switches for A/B rollback or production safety are permitted, provided the switch is locked ON during benchmarking and active execution fails loudly with zero `try/except` fallbacks or conditional dispatches back to native ops on test inputs.
- **No dataset or shape overfitting**: Confirm zero hardcoded shape checks, sequence-length special cases, prompt-specific shortcuts, or dataset-name branches tuned solely to public evaluation files.
- **Full element and numerical fidelity (two-way drift check)**: Confirm `NaN`/`Inf` count is zero, Golden Reference executes in FP32 (or higher), and elementwise absolute + relative tolerances (`allclose`) pass alongside task accuracy (mean error or cosine similarity alone is insufficient). If a fused kernel shifts slightly relative to an unfused BF16 baseline, compare against both FP32 Golden and unfused BF16 so real bugs are caught without falsely rejecting fusions that reduce BF16 rounding error. (For autoregressive generation parity such as Token-Forcing `k3_kl`, consult `ascend-vllm-tuning` card `06` if installed.)
- **Honest synchronization and end-to-end accounting**: Confirm explicit device synchronization (`torch_npu.npu.synchronize()` / `torch.cuda.synchronize()`) wraps timing, and confirm no hidden `.contiguous()`, layout conversion, or CPU transfer was shifted outside the timed boundary.
- **Framework and graph safety**: Confirm the change preserves static graph capture (e.g., ACLGraph / CUDA Graph), multi-stream concurrency safety (no shared unsynchronized global workspace), and stable peak memory without OOM drift.
- **Cold-start reproducibility and soak stability**: Confirm `02_submission/` starts cleanly from a wiped process/cache state, passes `check_submit.py` 100%, reproduces gains above `noise_floor` across repeated runs, and (before final submission) survives a sustained high-concurrency soak test with zero sporadic OOMs, timeouts, or hangs.

## 3. Organizer-Aligned Final Deliverables

Before final submission, assemble four assets directly from the repository state:

1. **Clean submission tree (`02_submission/`)**: Reproducible launch script and decoupled, upstream-ready patches free of debug artifacts.
2. **Causal ablation ledger (`04_memory/EXPERIMENT_LOG.md` + `results.csv`)**: Step-by-step measured impact of each promoted change from `EXP-000` to final `champion`.
3. **Negative knowledge summary (`04_memory/DEAD_ENDS.md`)**: Plausible optimizations and vendor defaults proven neutral or regressive on this workload, with hardware/framework root causes.
4. **Reproducible vendor bug reports (`04_memory/PITFALLS.md`)**: Minimal reproducers for compiler defects, flag regressions, or runtime edge cases uncovered during optimization.
