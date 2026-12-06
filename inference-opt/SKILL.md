---
name: inference-opt
description: Inference optimization and custom operator workflow across any hardware stack. Use when bootstrapping a benchmark harness and L1 sweep, diagnosing end-to-end serving bubbles or dark time, applying framework or L4 architecture surgery, breaking tuning stagnation, writing custom or low-corpus operators, auditing patches for reward hacking, or hardening reproducible submissions.
---

# inference-opt

Run inference and operator optimization as a **tight** empirical loop: ground in hardware physics, measure against an empirical Roofline **Speed-of-Light (SoL)** ceiling, isolate roles only where bias hurts, and verify every gain through an immutable **referee**.

## Operating Modes & Companion Skills

- **Campaign mode** (competitions or multi-week tuning): Lean workspace (`00_immutable/`, `02_submission/`, `03_experiments/EXP-NNN/`, `04_memory/`) via [`references/workspace-blueprint.md`](references/workspace-blueprint.md).
- **Standalone mode** (existing repo, single operator, one-off audit): Keep repo layout intact; apply Core Invariants with a git branch, read-only check command, and concise log; skip `FREEZE` packaging unless requested.
- **Companion (Ascend + vLLM)**: If `ascend-vllm-tuning` is installed, load its 6 cards (`01`–`06`) on demand (mapping Parity Tier 1/2/3 to Gate-1 / Gate-2 / `FREEZE`); in Campaign mode `inference-opt` owns branches and `04_memory/LEDGER.md` (Standalone may use `WORK_LOG.md`).

## Core Invariants

- **Calibrated phased floors**: Measure Day-1 baseline jitter (`sigma`) on cold-start runs to calibrate `noise_floor_pct` and `structural_gain_floor_pct` (zero hardcoded universal percentages). Enforce `structural_gain_floor_pct` in `STRUCTURAL`; drop to `noise_floor_pct` only when the human switches `phase` to `ENDGAME`.
- **Immutable referee**: Keep evaluation scripts, accuracy gates, and `CONTRACT.md` read-only with automated integrity verification ([`references/workspace-blueprint.md`](references/workspace-blueprint.md), [`references/anti-cheat-audit.md`](references/anti-cheat-audit.md)). Pause for human approval before modifying any referee file.
- **Physics over relative baseline**: Report every run by empirical Roofline *SoL* gap ratio, per-tier `device_duty_cycle`, and a 100% *4-bucket ledger* (compute, device wait/bubbles, non-core modules, *dark time*). Attribute *dark time* before tuning compute; when a ladder level stalls, explicitly declare the level exhausted and list remaining physical gaps instead of claiming "near-optimal".
- **Top-bottleneck & L2-before-L3**: Target a Top-3 bottleneck (aggregating repeated micro-ops by stage/pattern) clearing the **active phase floor**. Clear *dark time* and L2 bubbles/syncs first while device duty cycle is low; escalate to L3 custom kernels once hardware stays busy and math/HBM bandwidth dominates.
- **Ladder & phase progression**: Progress through `L1_SWEEP` -> `STRUCTURAL` -> `ENDGAME` -> `FREEZE` across **L1** (flags/env/threads), **L2** (graphs/bubbles/async/source surgery), **L3** (fusion/custom kernels/layout/overlap), and **L4** (parallelism/PD/quantization/prefix cache/speculative/paged batching). Sweep L1 once including **reverse ablation of vendor defaults**, log inversions in `LEDGER.md`, lock `L1`, and operate strictly on L2–L4 thereafter. Reserve ~20% of timed campaigns for `FREEZE`.
- **Two-scalpel clean-room & live memory**: Enforce **clean-room** isolation strictly where bias kills quality — **Red-Team** (breaking stagnation) and **Auditor** (pre-merge audit). Isolate experiments on `exp/EXP-NNN` with patch-tagged caches; run exploratory *spikes* on throwaway `spike/<topic>` branches. Update `04_memory/LEDGER.md` live (Promotions, Dead Ends, Vendor Pitfalls).

## Workflow Branches

### 1. Bootstrap & L1 Sweep (`phase: L1_SWEEP`)

Read [`references/workspace-blueprint.md`](references/workspace-blueprint.md), [`references/system-surgery-playbook.md`](references/system-surgery-playbook.md) (Section 1), and [`references/anti-cheat-audit.md`](references/anti-cheat-audit.md) (Section 1, `[Day-1 Core]` probes only).

1. Write consolidated `00_immutable/CONTRACT.md` (scoring weights, legal edit scope, startup/soak bounds, empirical Roofline, workload fingerprint).
2. Build `run_exp.sh`, `eval.py` (`--tier fast|full`), `check_submit.py`, and separate-pass `prof_digest.py`; calibrate `EXP-000` into `STATE.json`, lock `00_immutable/`, and commit `champion`.
3. Run one L1 sweep + vendor-default reverse ablation (log inversions in `LEDGER.md`, promote any winner via Gate-2 + Branch 5), then lock `L1` and set `phase: STRUCTURAL`.

**Done when**: `CONTRACT.md` and `STATE.json` hold calibrated values, `[Day-1 Core]` probes live inside locked `00_immutable/`, `EXP-000` reproduces cleanly, `champion` is committed, and `L1` is locked with `phase == STRUCTURAL`.

### 2. Diagnose & Propose

Read [`references/system-surgery-playbook.md`](references/system-surgery-playbook.md) (Sections 2–3) when targeting end-to-end serving or L4.

1. In one clean two-pass sequence, first write the objective 4-bucket wall-clock breakdown + Top-3 gaps into `03_experiments/EXP-NNN/CARD.md` (if *dark time* is in Top-3 or above the active floor, instrument and re-diagnose before proposing compute edits).
2. Append 1–3 proposals (<=6 lines each) clearing the active phase floor and L2-before-L3 priority.

**Done when**: breakdown sums to 100%, *dark time* is cleared or instrumented first, proposals pass the active gate, and the human approves one proposal or minimal timeboxed *spike* (~30 min).

### 3. Break Stagnation (Clean-Room Red-Team + Optional Scout)

Trigger on `stagnation_alarm` (consecutive runs failing the active phase floor in `STRUCTURAL` or `ENDGAME`).

1. Optionally scout the last 3 months of upstream PRs/issues and same-hardware community benchmarks (skip cleanly when offline).
2. Dispatch clean-room **Red-Team** (`workspace-blueprint.md` template; different model family when available) with only `CONTRACT.md`, latest diagnosis, `LEDGER.md` (Dead Ends/Pitfalls), and optional Scout notes to produce 3 paradigm-shifting L2–L4 options with engineering obstacles and mock/ablation *spikes*.
3. Execute approved *spike* on throwaway `spike/<topic>` (`run_exp.sh --spike`), record verdict, delete branch, and clear `stagnation_alarm`.

**Done when**: at least one *spike* executes on target hardware and returns a clear go/no-go signal against the active phase floor, with `stagnation_alarm` cleared.

### 4. Implement (`L2 / L3 / L4`)

Read [`references/system-surgery-playbook.md`](references/system-surgery-playbook.md) (L2/L4) or [`references/operator-playbook.md`](references/operator-playbook.md) (L3; attach `[L3 Custom Op]` probes and `01_grounding/API_CHEATSHEET.md` on demand, plus Paper Gate in `CARD.md`).

1. Implement on `exp/EXP-NNN` inside `02_submission/` (clean `patches/` or overlay modules, or `custom_ops/`; kill-switch locked ON during benchmarks; zero silent `try/except` fallbacks; documented deterministic dispatch thresholds allowed when both paths are verified).
2. Run Gate-1 (max 2 fixes) -> Gate-2 (validates active phase floor). On rejection, revert and append root cause to `LEDGER.md` (Dead Ends / Vendor Pitfalls).

**Done when**: Gate-2 passes accuracy, active-phase performance, and compliance checks with archived artifacts, or the branch is reverted with root cause logged in `LEDGER.md`.

### 5. Clean-Room Merge Audit

Read [`references/anti-cheat-audit.md`](references/anti-cheat-audit.md) (Sections 1–2) via clean-room **Auditor** (`workspace-blueprint.md` template) passing only `03_experiments/EXP-NNN/diff.patch` and logs. Record verdict + file/log evidence in `03_experiments/EXP-NNN/CARD.md`.

- **PASS**: merge into `champion`, update `STATE.json` (`champion` + reset `consecutive_stagnant_runs`), and append causal entry to `LEDGER.md` (Promotions).
- **FAIL**: reject merge, revert, and append root cause to `LEDGER.md` (Dead Ends).

**Done when**: `CARD.md` clears or rejects every audit check with evidence and `STATE.json` / `LEDGER.md` reflect the outcome.

### 6. Final Freeze & Deliverables (`phase: FREEZE` — Campaign Mode)

Switch `phase` to `FREEZE` (disables `stagnation_alarm`). Read [`references/anti-cheat-audit.md`](references/anti-cheat-audit.md) (Section 3).

1. Attach/run `--mode soak` & `--mode perturb`, clean-env fresh-apply cold start (within startup timeout), and repeated `check_submit.py` (fix any surfaced defect via Branch 4 + 5 with 0%-gain stability fixes allowed).
2. Deliver clean `02_submission/` + `04_memory/LEDGER.md` + `04_memory/results.csv`.

**Done when**: fresh-apply, soak, perturbation, and compliance checks all pass 100% on frozen `champion` and all deliverables are verified.
