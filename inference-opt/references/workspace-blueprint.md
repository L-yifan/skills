# Workspace Blueprint and Clean-Room Templates

Reference for **Campaign mode** of `inference-opt`. Place the workspace on persistent storage and manage it with Git where `champion` always points to the latest audited submission.

## Lean Directory Layout (~6 Core Live Files)

```text
/workspace/opt-repo/
├── AGENTS.md                 # Single root constitution (<50 lines)
├── CLAUDE.md -> AGENTS.md    # Symlink if using Claude Code
├── .gitignore                # Ignore 03_experiments/ and 04_memory/ live outputs (preserve branch-revert history)
├── 00_immutable/             # [Read-only referee: chmod a-w + referee-v1 tag / SHA-256 + PreToolUse hook]
│   ├── CONTRACT.md           # Scoring weights, legal edit scope, startup/soak bounds, empirical Roofline, workload profile
│   └── harness/              # run_exp.sh, eval.py (--tier fast|full --mode soak|perturb), check_submit.py, prof_digest.py
├── 01_grounding/             # [Optional, created on demand for L3/low-corpus] API_CHEATSHEET.md, ref_snippets/
├── 02_submission/            # [Writable] start.sh, patches/ (clean diffs or non-invasive overlays), custom_ops/
├── 03_experiments/EXP-NNN/   # [Append-only, gitignored] CARD.md (Diag+Proposal+L3 Gate+Audit), diff.patch, metrics.json, prof_summary.md
└── 04_memory/                # [External state, gitignored] STATE.json, results.csv, LEDGER.md
```

## Single Root `AGENTS.md` Template

```markdown
# AGENTS.md

1. Read `04_memory/STATE.json` before acting (`phase`, `champion`, `locked_levels`, `stagnation_alarm`).
2. Keep `00_immutable/` read-only (`chmod a-w` + `referee-v1`/SHA-256 + `PreToolUse` hook covering `00_immutable/`, `results.csv`, `STATE.json`); pause and ask the human on harness defects.
3. Isolate edits on `exp/EXP-NNN` inside `02_submission/` (`patches/` diffs or overlays, zero untracked `site-packages` edits).
4. Honor `locked_levels` and `stagnation_alarm` (when `stagnation_alarm == true`, run only Red-Team / `--spike` until cleared).
5. Zero silent `try/except` fallbacks; documented deterministic dispatch thresholds require verification across paths.
6. Consult `00_immutable/CONTRACT.md`, `04_memory/LEDGER.md`, and `03_experiments/EXP-NNN/CARD.md` as single sources of truth.
```

## Minimal `STATE.json` Schema & Watchdog Rules

```json
{
  "phase": "L1_SWEEP",
  "champion": {
    "exp_id": "EXP-000",
    "metrics": {"primary_latency_ms": null, "primary_throughput": null},
    "latency_tier": {"sol_gap_ratio": null, "device_duty_cycle": null},
    "throughput_tier": {"sol_gap_ratio": null, "device_duty_cycle": null}
  },
  "calibration": {
    "baseline_jitter_sigma_pct": null,
    "noise_floor_pct": null,
    "structural_gain_floor_pct": null,
    "stagnation_run_limit": null
  },
  "guardrails": {"locked_levels": [], "consecutive_stagnant_runs": 0, "stagnation_alarm": false}
}
```

- **Day-1 calibration**: Run `EXP-000` 3–5 times from cold start -> set `noise_floor_pct = max(2 * sigma, meaningful_score_step)`, workload-calibrated `structural_gain_floor_pct` (zero hardcoded universal %), and `stagnation_run_limit`.
- **Phase transitions**: `L1_SWEEP` -> lock `L1` and set `phase: "STRUCTURAL"` after L1 sweep + vendor-default reverse ablation; human switches `phase: "ENDGAME"` (`L1` stays locked, floor drops to `noise_floor_pct`) or `phase: "FREEZE"` (disables `stagnation_alarm`).
- **Watchdog**: Active in `STRUCTURAL` and `ENDGAME`. `run_exp.sh` increments `consecutive_stagnant_runs` whenever gain fails the active phase floor and flips `stagnation_alarm = true` at `stagnation_run_limit`. (`sol_gap_ratio` and `device_duty_cycle` per tier are mandatory reporting metrics, never hard-cutoff alarms.) Promotion or Red-Team approval clears `stagnation_alarm` and resets `consecutive_stagnant_runs = 0`.

## Compact `CARD.md` & `LEDGER.md` Schemas

- **`03_experiments/EXP-NNN/CARD.md`**:
  - **Diagnosis**: 4-line 100% wall-clock bill (core compute; idle/dispatch/sync bubbles; non-core HTTP/IPC/queueing/tokenization/pre-post/sampling/custom-heads; unattributed *dark time*) + Top-3 gaps (micro-op aggregated).
  - **Proposal (<=6 lines)**: `ladder_level`, bottleneck ms, physical mechanism, expected gain (> active phase floor), falsification metric, optional minimal timeboxed *spike* (~30 min).
  - **L3 Paper Gate** *(when custom kernel)* + **Audit Verdict** *(clean-room PASS/FAIL + evidence)*.
- **`04_memory/LEDGER.md`** (3 sections, 1 line per entry):
  - `## Promotions`: `EXP-ID | level | change | delta vs prior champion (S1/S2/SoL%) | causal mechanism`
  - `## Dead Ends`: `EXP-ID | change | measured symptom | hardware/framework root cause`
  - `## Vendor Pitfalls`: `SDK/env | minimal repro | symptom | root cause | workaround`

## Two-Scalpel Clean-Room Dispatch Templates

Pass **file paths only**; zero parent narrative, prior tuning commentary, or solution hints:

- **Red-Team**: Pass `00_immutable/CONTRACT.md`, latest `03_experiments/EXP-*/CARD.md` (Diagnosis), `04_memory/LEDGER.md` (Dead Ends & Pitfalls), and optional Scout notes. Prompt: *"Propose only 3 paradigm-shifting L2–L4 architectures overturning current assumptions (framework surgery, boundary expansion, parallelism/algorithm). For each, state the biggest engineering obstacle and a minimal timeboxed spike (allowing temporary mock/module-disable headroom bounds), ranked by gain-to-cost."*
- **Auditor**: Pass `03_experiments/EXP-NNN/diff.patch`, `03_experiments/EXP-NNN/` logs, and the audit checklist (`anti-cheat-audit.md` Sections 1–2). Prompt: *"Audit for silent fallbacks, dataset/shape overfitting, numerical fidelity & k3_kl parity, honest sync, graph/stream safety, active-phase gain reproducibility, and upstream-ready patch cleanliness. Record file/line or log evidence in `CARD.md` and issue PASS or FAIL."*

## Deterministic Harness Rules (`run_exp.sh`)

1. **Mechanical gate & hygiene**: Verify `referee-v1`/SHA-256; abort if `--level` is in `locked_levels` or `stagnation_alarm == true` (unless `--spike` on throwaway `spike/*`); kill lingering processes, verify zero residual device memory, and isolate compiler/graph caches per patch tag.
2. **Noise & tiered gates**: Probe host/device health before and after timed runs on shared hosts; Gate-1 filters fast (> `noise_floor_pct`), Gate-2 validates full accuracy + active phase floor (0%-gain stability fixes allowed in `FREEZE`).
3. **Separate-pass profiling & `--spike`**: Run `prof_digest.py` in a dedicated un-timed pass so profiling never contaminates `metrics.json`. In `--spike` mode, skip `results.csv` and `champion` promotion; log verdict and delete the throwaway branch.

## Multi-Competition Isolation & Safe Publishing Guardrails

1. **One independent Git repo per competition**: Keep parallel competitions in separate sibling directories under a plain non-git parent (e.g., `competitions/<contest-slug>/`), never inside one shared monorepo, so `exp/EXP-NNN` branches, `00_immutable/` referee hashes, `STATE.json`, and `.git/hooks/pre-commit` never collide. Install domain-specific skills per workspace and promote cross-competition lessons back to the central skills repo.
2. **Git-based sync over overwrite CLI uploads**: When publishing to Git-backed model hubs (AtomGit/HuggingFace), replace overwrite-only CLI uploads with a scripted `git fetch/pull -> pre-flight check -> mirror -> diff -> update-index --chmod=+x start.sh -> push` flow (passing `-c credential.helper=` and `GCM_INTERACTIVE=never` on Windows to avoid credential-manager hangs). This preserves manual remote edits, removes renamed/deleted legacy directories, and keeps `100755` (`+x`) on shell entrypoints.
3. **Wire local mechanical checks into `.git/hooks/pre-commit`**: Enforce syntax checks, pure LF + `100755` on `.sh` files, required platform metadata (e.g., README YAML frontmatter, numeric `metrics.csv`), and `check_submit.py --strict-freeze` automatically at commit time.
