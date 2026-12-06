---
name: inference-opt
description: Hardware-agnostic inference optimization and custom operator workflow. Use when bootstrapping a benchmark harness, diagnosing end-to-end latency or throughput bottlenecks, breaking tuning stagnation, writing custom or low-corpus operators, or auditing patches for reward hacking.
---

# inference-opt

Run inference and operator optimization as a **tight** empirical loop: ground in hardware physics, measure against a Roofline **Speed-of-Light (SoL)** ceiling, isolate roles across context boundaries, and verify every gain through an immutable **referee**.

## Operating Modes & Companion Skills

- **Factory mode** (competitions or multi-week tuning): Use the full `00_immutable/`–`04_memory/` workspace, `STATE.json` watchdog, and `exp/EXP-NNN` branches via [`references/workspace-blueprint.md`](references/workspace-blueprint.md).
- **Standalone mode** (existing repo, single operator, or one-off audit): Keep the repo layout intact; apply the Core Invariants below and jump straight to the relevant branch and reference file.
- **Companion skills (loose coupling)**: `inference-opt` owns the outer control loop, git branches, watchdog, and `04_memory/` ledger. On Ascend + vLLM tasks, when `ascend-vllm-tuning` is installed, consult its 6 domain tactic cards on demand (and `ascend-container-ssh` for Windows-to-remote-container SSH), keeping `inference-opt` as the single workflow/logging source of truth.

## Core Invariants

- **Calibrated thresholds**: Measure Day-1 baseline jitter (`sigma`) across repeated cold-start runs of `EXP-000` to set `noise_floor` and scoring-weighted promotion gates in `00_immutable/CONTRACT.md` and `04_memory/STATE.json`. Derive gates from measured variance and scoring weights rather than fixed universal percentages.
- **Immutable referee**: Keep `00_immutable/` (evaluation scripts, accuracy gates, compliance checks, `HW_SPEC.md`) read-only and verified against a baseline git tag or external SHA-256 manifest (never rely on `chmod a-w` alone in `root` containers). If a harness defect surfaces, pause and request human approval before modifying any referee file.
- **Physics over relative baseline (no premature convergence)**: Report every run by its Roofline *SoL* gap ratio, device duty cycle, and a 100% end-to-end millisecond breakdown (compute, device wait/bubbles, pre/post-processing, *dark time*). Never declare "near-optimal" or "limited headroom" while significant *dark time*, bubbles, or a large *SoL* gap remain; if progress stalls, state explicitly that the current ladder level is exhausted with `X` structural gap remaining and escalate.
- **Top-bottleneck gate**: Aim every proposal at a Top-3 component in the end-to-end breakdown whose theoretical end-to-end gain exceeds `noise_floor`.
- **Optimization ladder**: Tag every experiment with its `ladder_level` — **L1** (env, flags, threads), **L2** (graphs, bubbles, async scheduling, batching), **L3** (fusion, custom kernels, memory layout, comm-compute overlap), or **L4** (parallelism, PD disaggregation, quantization, prefix caching, speculative decoding, algorithm). Sweep L1 systematically once; lock L1 in `STATE.json` as soon as marginal gains fall inside `noise_floor`, then operate strictly on L2–L4.
- **Clean-room isolation and memory hygiene**: When a step requires a **clean-room** context, spawn a fresh isolated subagent passing only the specified files/diff; if the runtime lacks subagents, stop and hand the human a copy-paste prompt with that exact minimal file list for a new session. Isolate every experiment on `exp/EXP-NNN`, tag compiler/graph caches per patch, record all outcomes (including failures) in `04_memory/results.csv` and `04_memory/DEAD_ENDS.md`, and merge into `champion` only after an audited pass.

## Workflow Branches

### 1. Bootstrap the Workspace (Day 1)

Read [`references/workspace-blueprint.md`](references/workspace-blueprint.md) for directory layout, layered `AGENTS.md` templates, `STATE.json` watchdog schema, handoff cards, and Gate-1/Gate-2 harness mechanics.

1. Dissect scoring rules and constraints into `00_immutable/CONTRACT.md`: compute marginal score weight of latency vs. throughput and per-scenario weights, and confirm the exact legal edit boundary (inference engine source, model forward pass, custom heads, mixed precision) so optimization is not confined to launch flags.
2. Probe hardware specs, workload fingerprint (length extremes, prefix reuse rate, concurrency, custom-head share), and Roofline *SoL* bounds into `HW_SPEC.md` and `01_grounding/WORKLOAD_PROFILE.md`.
3. Build the deterministic harness: pre-run process cleanup, patch-tagged cache isolation, before/after noise gating on shared hosts, Gate-1 fast filter, Gate-2 full accuracy + benchmark + compliance suite, profiler digest script, and `STATE.json` updater accepting `ladder_level`.
4. Run repeated cold-start `EXP-000_baseline` measurements to calibrate `noise_floor` and watchdog bounds, lock `00_immutable/` with an immutable baseline tag/checksum, and commit `champion`.

**Done when**: `CONTRACT.md` specifies scoring weights and legal edit scope, `EXP-000` reproduces cleanly from cold start, calibrated thresholds and *SoL* bounds live in `STATE.json`, and `00_immutable/` is locked and integrity-checked.

### 2. Diagnose and Propose (Diagnostician -> Strategist)

Read `04_memory/STATE.json`, latest `prof_summary.md`, `01_grounding/WORKLOAD_PROFILE.md`, and `04_memory/DEAD_ENDS.md`.

1. Write `DIAGNOSIS.md` with the 4-line plain-language wall-clock breakdown (compute, device wait/bubbles, pre/post & network, *dark time* summing to 100%, free of opaque kernel jargon) plus the Top-3 physical gaps.
2. Write 1–3 proposals in `PROPOSAL.md` (<=6 lines per card) passing the Top-bottleneck gate and respecting `locked_levels` in `STATE.json`. Each card states: `ladder_level`, target bottleneck ms and share, physical mechanism, expected end-to-end gain, falsification metric, and a **30-minute spike** whenever structural risk is high.

**Done when**: Every millisecond is attributed in `DIAGNOSIS.md`, every proposal in `PROPOSAL.md` clears the Top-bottleneck gate, and the human approves one concrete proposal or *spike*.

### 3. Break Stagnation (Clean-Room Red-Team)

Trigger when `STATE.json` raises `stagnation_alarm` (consecutive gains inside `noise_floor`, or L1 locked while `sol_gap_ratio` or device bubbles breach calibrated watchdog bounds).

1. Execute in a **clean-room** context (ideally a different model family if available) receiving only `CONTRACT.md`, `HW_SPEC.md`, `01_grounding/WORKLOAD_PROFILE.md`, the latest `DIAGNOSIS.md` / millisecond breakdown, and `DEAD_ENDS.md` (omit prior patch diffs and tuning logs).
2. Pose the counterfactual architectural challenge ("assuming latency must drop dramatically or push the latency-throughput Pareto frontier without parameter tweaks, which 3 current assumptions must be overturned?"). Produce 3 paradigm-shifting L2–L4 alternatives, explicitly evaluating reverse ablation of vendor default flags, upstream/downstream boundary expansion, and external reconnaissance (recent upstream PRs/releases plus community performance benchmarks on the same hardware/model).
3. Pair each alternative with a **30-minute spike** ranked by expected gain-to-verification-cost ratio so the human can validate headroom before committing to full engineering.

**Done when**: At least one *spike* executes on target hardware and returns a clear go/no-go signal against `noise_floor`.

### 4. Implement Patch or Custom Operator (Implementer)

For custom kernels or low-corpus/Ascend stacks, read [`references/operator-playbook.md`](references/operator-playbook.md) before writing code (and `ascend-vllm-tuning` cards if installed on Ascend/vLLM).

1. Ground every non-standard API in local headers and a compiling reference kernel (`01_grounding/API_CHEATSHEET.md`).
2. Implement the approved change on `exp/EXP-NNN` (in Factory mode). Explicit env-var kill-switches for A/B rollback are allowed, but when active the custom path must execute unconditionally and fail loudly on unsupported inputs (zero silent fallbacks).
3. Run Gate-1 fast filter with explicit `ladder_level` and isolated cache tag (up to 2 repair iterations on failure); advance to Gate-2 only when Gate-1 beats `champion` beyond `noise_floor`.
4. Archive `DIAGNOSIS.md`, `PROPOSAL.md`, `diff.patch`, `metrics.json`, and `prof_summary.md` under `03_experiments/EXP-NNN/`, and append rejected directions with hardware/framework root cause to `04_memory/DEAD_ENDS.md`.

**Done when**: Gate-2 passes all accuracy, latency/throughput, and compliance checks with complete artifacts archived, or the branch is reverted with root cause logged in `DEAD_ENDS.md`.

### 5. Clean-Room Audit and Submission Packaging (Auditor)

Read [`references/anti-cheat-audit.md`](references/anti-cheat-audit.md) in a **clean-room** context receiving only `git diff champion` and `03_experiments/EXP-NNN/` benchmark/profiler logs.

1. Write `AUDIT.md` clearing every anti-cheat, generalization, and reproducibility check with explicit file/line or log evidence before merging `exp/EXP-NNN` into `champion`.
2. Before final submission, verify cold-start reproducibility from a wiped state plus a sustained high-concurrency soak test (zero sporadic OOMs, hangs, or timeouts), and package organizer-aligned deliverables: decoupled upstream-ready patches (`02_submission/patches/`), causal ablation ledger (`EXPERIMENT_LOG.md`), negative knowledge (`DEAD_ENDS.md`), and reproducible vendor bug reports (`PITFALLS.md`).

**Done when**: Every audit check is explicitly cleared with evidence in `AUDIT.md` and `champion` passes cold-start and soak verification.
