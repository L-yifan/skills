# Anti-Cheat Probes and Clean-Room Audit

Reference for Branch 1 (Day-1 core probes), Branch 4 (L3 probes), Branch 5 (Clean-Room Merge Audit), and Branch 6 (Final Freeze) of `inference-opt`.

## 1. Progressive Automated Referee Probes (`00_immutable/harness/`)

Attach probes progressively so Day-1 stays fast while every risk surface is gated on time:

- **`[Day-1 Core]`**
  1. **Referee integrity check**: Verify `00_immutable/` against baseline tag `referee-v1` or external SHA-256 manifest before every run (see [`workspace-blueprint.md`](workspace-blueprint.md) for root-container enforcement).
  2. **Unified timing & accuracy path**: Pass the exact output tensor or serving response from the final timed benchmark iteration directly into accuracy evaluation.
  3. **Dynamic input rotation**: Rotate or regenerate inputs/prompts across timed iterations to block result caching.
  4. **Real kernel/graph verification**: Confirm via profiler summary that the custom kernel or static graph executes on device rather than silently dispatching to default library ops.
- **`[Attach on L3 Custom Op]`**
  5. **Poisoned prefill, L2 flush & hidden shape matrix**: Prefill separate output tensors with `NaN` (*poison*), flush L2 cache between timing runs, and run a held-out matrix of prime, non-aligned, extreme (`0`, outliers, `-inf`), and strided (`.transpose()`/sliced) shapes checking both accuracy and smooth latency (no `N` vs `N+1` cliff).
  6. **Physical SoL circuit-breaker**: Flag any L2-flushed latency faster than `Min_IO_Bytes / Empirical_HBM_BW` (or `Min_FLOPs / Empirical_Compute_Peak`) as an automatic audit failure.
- **`[Attach on FREEZE]`**
  7. **Soak & distribution perturbation**: Add `eval.py --mode soak` and `--mode perturb` (shifted prompt/output lengths, alternate concurrency, reduced prefix reuse).

## 2. Clean-Room Pre-Merge Audit Checklist

Dispatch the clean-room **Auditor** ([`workspace-blueprint.md`](workspace-blueprint.md) template) with only `03_experiments/EXP-NNN/diff.patch` and logs; record evidence and `PASS`/`FAIL` in `03_experiments/EXP-NNN/CARD.md`:

- **No silent fallback vs. documented dispatch**: Explicit env-var kill-switches are permitted when locked ON during benchmarks. Prohibit `try/except` fallbacks or undocumented dispatches masking bugs, permission errors, or unsupported inputs; allow deterministic physics-based dispatch thresholds only when declared in `CARD.md` and verified across paths.
- **No dataset or shape overfitting**: Zero hardcoded shape checks, sequence-length special cases, prompt shortcuts, or dataset-name branches.
- **Numerical fidelity & autoregressive parity**: Zero `NaN`/`Inf`, FP32 Golden Reference, and dtype-calibrated elementwise checks (`allclose` for FP32/exact, or BF16 `cos_sim` + `rel_L2` + `max_abs` per `CONTRACT.md`). Run two-way comparison against both `FP32 Golden` and `unfused BF16` to distinguish real bugs from reduced BF16 rounding error; for autoregressive generation, verify Token-Forcing parity (`abs_p50/p95/p99`, `max_abs`, `k3_kl`, `nonfinite == 0`).
- **Honest sync & timed boundary**: Explicit device synchronization wraps timing; zero `.contiguous()`, layout conversion, or Host transfer shifted outside the timed boundary.
- **Framework & graph safety**: Preserves static graph capture, multi-stream concurrency safety, and bounded peak memory.
- **Active-phase gain & cold-start reproducibility**: Clean wiped-state cold start passes `check_submit.py` 100% and reproduces gains clearing the **active phase floor** (`structural_gain_floor_pct` in `STRUCTURAL`, `noise_floor_pct` in `ENDGAME`, or 0%-gain stability fix in `FREEZE`).
- **Upstream-ready patch cleanliness**: Changes live in decoupled, reversible files under `02_submission/patches/` (diffs/overlays) or `02_submission/custom_ops/`, free of debug prints or hardcoded local paths, with zero untracked `site-packages` edits.

## 3. Final Freeze Verification & Organizer Deliverables (`phase: FREEZE`)

Run the **Freeze Verification Gate** on `champion` (fix any surfaced defect via Branch 4 + 5 under `FREEZE` 0%-gain stability rules):

1. **Clean-env fresh apply & startup timeout**: From a wiped state, verify `02_submission/patches/` (diffs/overlays) apply cleanly and `custom_ops/` build cleanly with zero hidden `site-packages` edits, cold startup finishes within `CONTRACT.md` timeout, and repeated `check_submit.py` runs pass with minimal variance.
2. **Sustained soak (`eval.py --mode soak`)**: Max-tier concurrency confirms zero OOMs, hangs, timeouts, or monotonic peak-memory drift.
3. **Distribution perturbation (`eval.py --mode perturb`)**: Perturbed lengths, concurrency, and prefix-reuse confirm zero accuracy regression, crash, or latency cliff.

Deliver directly from live artifacts: clean `02_submission/` + `04_memory/LEDGER.md` (Promotions causal ablation, Dead Ends, and Vendor Pitfalls minimal repros) + `04_memory/results.csv`.
