# Workspace Blueprint and Agent Architecture

Reference for Branch 1 (Bootstrap the Workspace) of `inference-opt`. Place the workspace on persistent container storage and manage it with Git where `champion` always points to the latest audited submission.

## Directory Layout and Permissions

```text
/workspace/opt-repo/
├── AGENTS.md                    # Root constitution and router (<100 lines)
├── CLAUDE.md -> AGENTS.md       # Symlink if using Claude Code
├── .agents/skills/              # Repo-local role skills if needed
│
├── 00_immutable/                # [Read-only referee: chmod a-w + baseline git tag / PreToolUse hook]
│   ├── AGENTS.md                # Local read-only boundary & human-unlock protocol
│   ├── CONTRACT.md              # Scoring marginal weights, accuracy gates, calibrated noise_floor, legal edit scope
│   ├── HW_SPEC.md               # Chip, empirical HBM BW, peak FLOPs, UB/SRAM, alignment, SDK version, Roofline SoL
│   └── harness/
│       ├── run_exp.sh           # Clean -> verify integrity -> start -> eval -> digest -> stop -> update STATE
│       ├── eval_fast.py         # Gate-1 fast filter (short warm-up, hard accuracy subset, core speed check)
│       ├── eval_full.py         # Gate-2 full accuracy + multi-scenario latency/throughput + repeated runs
│       ├── check_submit.py      # End-to-end compliance and submission validator
│       └── prof_digest.py       # Condense raw profiler CSV/trace into a <=10-line bottleneck table
│
├── 01_grounding/                # [Read-only reference] Anti-hallucination anchors
│   ├── API_CHEATSHEET.md        # Real signatures extracted from local SDK headers
│   ├── WORKLOAD_PROFILE.md      # Input/output length stats, prefix reuse rate, concurrency, custom-head share
│   └── ref_snippets/            # Minimal compiling kernels/plugins verified on this container
│
├── 02_submission/               # [Primary writable area] Clean submission payload
│   ├── AGENTS.md                # Patch hygiene and build commands
│   ├── start.sh                 # Service launch script
│   ├── patches/                 # Decoupled patches against inference engine or model code
│   └── custom_ops/              # Custom kernels and build scripts
│
├── 03_experiments/              # [Append-only snapshots] One folder per EXP-NNN
│   └── EXP-000_baseline/
│       ├── DIAGNOSIS.md         # 4-line plain-language time breakdown + Top-3 physical gaps
│       ├── PROPOSAL.md          # <=6-line approved proposal card (includes ladder_level)
│       ├── diff.patch           # Exact git diff against champion
│       ├── metrics.json         # Structured accuracy, latency, throughput, variance, startup time
│       ├── prof_summary.md      # Condensed trace/pipe digest
│       ├── AUDIT.md             # Clean-room auditor verdict and file/log evidence
│       └── server.log           # Truncated key runtime logs
│
└── 04_memory/                   # [External state] Single source of truth across clean-room restarts
    ├── AGENTS.md                # Logging schemas
    ├── STATE.json               # Machine-updated live dashboard and watchdog flags
    ├── results.csv              # Script-appended experiment table
    ├── EXPERIMENT_LOG.md        # Causal narrative ledger (directly reusable as final report)
    ├── DEAD_ENDS.md             # Falsified hypotheses and performance regressions with root causes
    └── PITFALLS.md              # Verified container, compiler, driver, and framework quirks
```

## Layered `AGENTS.md` Templates

Keep root `AGENTS.md` concise so always-loaded context stays lean; push directory-specific conventions into local `AGENTS.md` files.

### Root `AGENTS.md`

```markdown
# AGENTS.md

## Session Boot Order
1. Read `04_memory/STATE.json` to get current champion metrics, locked levels, and watchdog flags.
2. Load only the files listed under your assigned role in the Route Table.

## Hard Rules
- Keep `00_immutable/` read-only; pause and ask the human if a harness defect appears.
- Isolate edits on `exp/EXP-NNN` inside `02_submission/`; merge to `champion` only after clean-room audit.
- Execute custom paths unconditionally; fail loudly on unsupported inputs.
- Respect `locked_levels` in `04_memory/STATE.json`.

## Route Table
- Diagnose: `00_immutable/HW_SPEC.md`, latest `prof_summary.md`, `01_grounding/WORKLOAD_PROFILE.md` -> write `DIAGNOSIS.md`
- Strategize: `00_immutable/CONTRACT.md`, latest `DIAGNOSIS.md`, `04_memory/results.csv`, `04_memory/DEAD_ENDS.md` -> write `PROPOSAL.md`
- Implement: `01_grounding/API_CHEATSHEET.md`, `04_memory/PITFALLS.md`, `02_submission/AGENTS.md`
- Audit: clean-room subagent/session with `git diff champion` and `03_experiments/EXP-NNN/` only -> write `AUDIT.md`
```

### Local `AGENTS.md` Notes

- `00_immutable/AGENTS.md`: State that all files are read-only referee assets checked against an immutable git baseline tag (e.g., `referee-v1`) or external SHA-256 manifest before every run. Note that `chmod a-w` does not block `root` containers, so pair it with baseline integrity checks or a `PreToolUse` hook; escalate harness defects to the human, who unlocks (`chmod -R u+w`), patches, re-locks, and advances the baseline tag.
- `02_submission/AGENTS.md`: State the exact build/launch commands and require engine modifications to live as clean reversible files in `patches/` rather than untracked edits in global `site-packages`.
- `04_memory/AGENTS.md`: State that `results.csv` and `STATE.json` are written strictly by `run_exp.sh`; require every `DEAD_ENDS.md` entry to include experiment ID, change summary, measured symptom, and root-cause hypothesis.

## `STATE.json` Schema and Watchdog Calibration

Invoke `run_exp.sh --exp EXP-NNN --level L1|L2|L3|L4` (or let `run_exp.sh` parse `ladder_level` from `PROPOSAL.md`) so the harness updates `04_memory/STATE.json` deterministically at the end of every run:

```json
{
  "champion": {
    "exp_id": "EXP-000",
    "branch": "champion",
    "metrics": {"primary_latency_ms": 0.0, "primary_throughput": 0.0},
    "sol_gap_ratio": 0.0,
    "device_duty_cycle": 0.0
  },
  "calibration": {
    "baseline_jitter_sigma_pct": 0.0,
    "noise_floor_pct": 0.0,
    "stagnation_run_limit": 3,
    "l1_lock_stagnant_limit": 2,
    "sol_gap_alarm_ratio": 2.0,
    "duty_cycle_alarm_floor": 0.7
  },
  "guardrails": {
    "l1_experiments_used": 0,
    "l1_consecutive_stagnant": 0,
    "locked_levels": [],
    "consecutive_stagnant_runs": 0,
    "stagnation_alarm": false
  },
  "next_required_action": "DIAGNOSE_AND_PROPOSE"
}
```

### Watchdog Rules

- **Day-1 calibration**: Run `EXP-000` 3–5 times from cold start, compute standard deviation `sigma`, and set `noise_floor_pct = max(2 * sigma, meaningful_score_step)`. Calibrate `sol_gap_alarm_ratio` and `duty_cycle_alarm_floor` in `calibration` to match the workload class (stricter for isolated operators, looser for full HTTP serving stacks).
- **Automatic L1 lock**: Whenever `run_exp.sh` logs an `L1` experiment, increment `l1_experiments_used` and update `l1_consecutive_stagnant` (reset to 0 if gain > `noise_floor_pct`). Once `l1_consecutive_stagnant >= l1_lock_stagnant_limit` after the initial L1 sweep, `run_exp.sh` appends `"L1"` to `locked_levels` automatically.
- **Stagnation alarm**: Set `stagnation_alarm = true` and `next_required_action = "TRIGGER_RED_TEAM_ESCALATION"` whenever `consecutive_stagnant_runs >= stagnation_run_limit` (gains inside `noise_floor_pct`), or when `"L1"` is in `locked_levels` while `sol_gap_ratio >= sol_gap_alarm_ratio` or `device_duty_cycle <= duty_cycle_alarm_floor`.

## Handoff Card Templates

Keep human-facing handoffs compact and jargon-free so non-specialists can steer decisions in seconds:

- **`DIAGNOSIS.md` (4-line plain-language wall-clock bill, summing to 100%)**:
  1. Core device compute: `X ms (A%)`
  2. Device idle / CPU dispatch / sync bubbles: `Y ms (B%)`
  3. Pre/post-processing, tokenization, serialization: `Z ms (C%)`
  4. Unattributed *dark time*: `W ms (D%)` — plus Top-3 physical gaps vs. Roofline *SoL*.
- **`PROPOSAL.md` (<=6 lines per proposal card)**:
  1. `ladder_level`: `L2 | L3 | L4` (never a locked level)
  2. Empirical bottleneck: `[module/bubble/kernel]` = `X ms (Y%)`
  3. Physical mechanism: exact wait eliminated or bytes/FLOPs cut -> target `X' ms`
  4. Expected end-to-end gain: `>= Z%` (must exceed `noise_floor_pct`)
  5. Falsification metric: intermediate metric (e.g., bubble %, HBM bytes) that triggers immediate revert if unchanged
  6. 30-minute *spike* (if high risk): minimal mock/ablation experiment and expected gain-to-cost rationale

## Deterministic Harness Mechanics (`run_exp.sh`)

1. **Pre-run hygiene and patch-tagged cache isolation**: Verify `00_immutable/` integrity against the immutable baseline git tag (`git diff --exit-code referee-v1 -- 00_immutable/`) or external read-only SHA-256 manifest, terminate lingering server/worker processes, and confirm zero residual device memory usage. Isolate AOT/JIT/graph cache directories per patch tag (e.g., `VLLM_CACHE_ROOT`, `TRITON_CACHE_DIR`, `ASCEND_CACHE_PATH`) so stale compiled artifacts never silently shadow in-memory runtime patches.
2. **Before/after noise gating (shared hosts)**: Probe host latency and symmetric per-device health immediately before and after timed benchmarks; if shared-host jitter spikes, wait for recovery and re-measure instead of attributing noise to code changes.
3. **Gate-1 fast filter**: Confirm clean cold startup, run a compact adversarial accuracy slice, run one core workload latency/throughput check after fixed warmup, and verify custom kernel/graph activation (with any A/B kill-switch locked ON). Halt immediately on regression or failure.
4. **Gate-2 full verification**: Run only when Gate-1 clears `champion` beyond `noise_floor_pct`. Execute full accuracy datasets, all concurrency tiers with repeated median aggregation, and `check_submit.py`.
5. **Atomic recording**: Write `03_experiments/EXP-NNN/` artifacts, append one row (including `ladder_level`) to `04_memory/results.csv`, recompute `04_memory/STATE.json`, and leave `champion` untouched until `AUDIT.md` clears.
