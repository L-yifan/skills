---
name: ascend-container-ssh
description: >-
  Designed to assist Windows hosts with connecting to, transferring scripts/files
  with, probing, and debugging inside remote Ascend NPU compute containers (such
  as HiDevLab, AtomGit, and cloud Ascend containers) over persistent
  single-connection SSH multiplexing, while remaining reusable for general
  remote Linux compute containers. Use whenever establishing SSH sessions,
  running multi-line commands, syncing files, or gating shared-host noise on
  Ascend or cloud compute containers.
---

# Ascend Container SSH & Shared-Cloud Debugging

## 1. Persistent Single-Connection SSH Workflow

Avoid spawning per-command SSH handshakes or leaking passwords/tokens into
prompts, logs, or scripts. Reuse one long-lived tunnel via
[scripts/ssh_mux.py](./scripts/ssh_mux.py) (Git-for-Windows `ssh.exe` +
keepalive + remote stdin/stdout JSON worker loop):

1. **Stage & Connect (Zero-Plaintext Credentials)**:
   - Ask the user to copy the SSH command to clipboard, then run:
     `python3 <skill_dir>/scripts/ssh_mux.py stage-cmd`
   - Ask the user to copy the password (if password-auth) to clipboard, then
     start the background daemon:
     `python3 <skill_dir>/scripts/ssh_mux.py daemon --pass-from-clipboard`
   - Verify health with `status`, then run two consecutive read-only probes
     (`exec "echo probe1"` / `exec "echo probe2"`) and confirm the same
     `ssh_pid` and `remote_pid`.
2. **Command & Multi-Line Script Execution**:
   - Short commands: `exec "<cmd>"` (default timeout `600s`; pass `--timeout 1500`
     or higher for full multi-case benchmarks and long builds).
   - Multi-line bash/python scripts (avoids Windows PowerShell quoting/BOM/CRLF
     bugs): pipe via `exec --script-stdin --interpreter <bash|python3>` or pass
     `exec --script-file <local_path> --interpreter <bash|python3>` (auto-strips
     UTF-8 BOM, normalizes CRLF→LF, and transports via Base64). In Windows
     PowerShell 5.1, always use single-quoted here-strings (`@' ... '@`) for bash
     scripts so `$VAR` and `$(cmd)` are not expanded locally before transport.
3. **File Synchronization**:
   - Upload single file (normalizing `.sh`/text to LF): `put <local> <remote> --lf`
   - Download single or batch files: `get <remote> <local>` or
     `get-many <remote1>::<local1> <remote2>::<local2> ...`
4. **Session Hygiene & Security**:
   - Never print, echo, or commit SSH jump tokens, passwords, or private
     container IPs.
   - Only ask the user to refresh credentials when `status` / `exec` confirms
     the tunnel is genuinely dead and cannot reconnect.
   - Use `SSH_MUX_STATE_DIR` to isolate concurrent sessions against different
     containers.

## 2. Ascend Container Probe-First & Resource Hygiene

Before downloading weights, installing packages, or launching training/serving:

1. **Probe First**: Check disk mounts (`df -h`), `/dev/shm` size, cgroup RAM
   limit (`memory.max` / `memory.limit_in_bytes`), cgroup CPU quota
   (`cpu.cfs_quota_us` / `cpu.cfs_period_us` — container `nproc` may report `1`
   on multi-core quotas), NPU/accelerator topology (`npu-smi info` /
   `nvidia-smi`), and actual CANN/Python runtime paths (vendor images often
   place the ML stack under `/usr/local/python3.x/bin/python` rather than
   `/usr/bin/python3`).
2. **Data-Volume Cache Redirection**: Direct all weights, datasets, logs, and
   compiler/runtime caches (`VLLM_CACHE_ROOT`, `TRITON_CACHE_DIR`,
   `ASCEND_CACHE_PATH`, `TORCH_EXTENSIONS_DIR`, `ASCEND_PROCESS_LOG_PATH`,
   `HF_HOME`) onto large writable volumes (`/data`, `/workspace`) rather than
   the small `/` overlay.
3. **Dependency & Line-Ending Safety**:
   - On vendor pre-built Ascend images, install auxiliary CLIs with `--no-deps`
     so native CANN/`torch_npu`/PyTorch stacks are not overwritten.
   - Enforce pure LF (`\n`) and `+x` permissions on all `.sh` files edited on
     Windows (use `put --lf` and repo `.gitattributes`).

## 3. Shared-Cloud Observability & Clean A/B Discipline

1. **Before & After Noise Gating**: On shared cloud hosts, probe symmetric
   NPU/worker latency and host load **before and after** every benchmark. If
   host jitter is detected, wait for recovery and retest rather than
   misattributing noise to code changes.
2. **Cache-Tag Isolation**: Whenever toggling runtime patches, graph modes, or
   kernel fusions, tag compiler/AOT cache directories (e.g. `JEV_CACHE_TAG`) so
   stale compiled artifacts never silently shadow new code.
3. **Safe Script Self-Test**: When modifying `ssh_mux.py`, validate with
   `--mock-local` under an isolated `SSH_MUX_STATE_DIR` so live remote sessions
   are never disrupted.
