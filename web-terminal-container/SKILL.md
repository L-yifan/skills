---
name: web-terminal-container
description: >-
  Operate remote compute containers (such as AtomGit Model Agent or cloud
  Ascend/GPU pods) that expose only a browser-based Web terminal (ttyd /
  xterm.js) without native SSH. Use when connecting to a browser terminal URL
  via ego-browser, bypassing outer SPA iframe freezes by opening the direct
  ttyd endpoint, reading lossless xterm.js buffer output with a reusable
  sentinel runner, managing long-running jobs, and syncing code/logs via a
  private Git repository. Pair with `ascend-container-ssh` for Ascend
  probe-first and shared-cloud hygiene once connected.
---

# Web Terminal Container Workflow (ttyd / xterm.js via ego-browser)

Use this skill when a remote container only provides a browser Web terminal
(no SSH entry). If the container exposes SSH, use `ascend-container-ssh`
instead.

## 1. Establish a Direct `ttyd` Session (Avoid Outer SPA Freezes)

1. Read the `ego-browser` skill first and open the platform portal URL in `p1`
   within a single persistent TaskSpace.
2. Inspect `p1.snapshot()` to locate the embedded terminal `iframe` URL (e.g.,
   `.../__ttyd`).
3. Keep `p1` open (for remaining quota display or file-upload UI), and open the
   direct `ttyd` URL in `p2` via `await task.newPage()` + `await p2.goto(url)`.
4. Execute all terminal commands on `p2`. Avoid clicking inside the outer SPA's
   iframe or using `screenshot()` to read text output: direct `p2` avoids SPA
   `PageUnresponsiveError` freezes and enables lossless text reads from
   `window.term.buffer.active`.

## 2. Sentinel-Based Command Execution (`scripts/ttyd_run.mjs`)

Do not author a throwaway `round-NN.mjs` script or rely on fixed
`waitForTimeout()` sleeps for every command. Use the reusable runner
[scripts/ttyd_run.mjs](./scripts/ttyd_run.mjs):

1. Write a UTF-8 JSON request to `<os.tmpdir()>/ttyd_req.json` (on Windows:
   `$env:TEMP\ttyd_req.json`), because `ego-browser nodejs` does not inherit
   shell environment variables or working directory:
   ```json
   {
     "spaceId": 6,
     "pageLabel": "p2",
     "cmd": "npu-smi info",
     "timeoutMs": 60000,
     "outFile": "C:/Users/<user>/AppData/Local/Temp/ttyd_out.txt"
   }
   ```
   - For multi-line scripts, set `"cmdFile": "C:/abs/path/script.sh"` (and
     optional `"interpreter": "bash"` or `"python3"`). The runner strips any
     UTF-8 BOM, normalizes CRLF to LF, and transports the script via Base64 so
     terminal line-wrap or shell quoting never corrupts it.
2. Execute via `ego-browser`:
   ```powershell
   ego-browser nodejs -e "await import('file:///d:/Desktop/competition/minimax-h3-image-a3/.agents/skills/web-terminal-container/scripts/ttyd_run.mjs')"
   ```
3. The runner wraps the command with `printf`-formatted unique start/end
   sentinels (so bash command echo never triggers a false match), polls
   `window.term.buffer.active` via `waitForFunction()`, and returns
   `{ exitCode, totalLines, truncated, outFile, output }` immediately on
   completion.

## 3. Long-Running Jobs & Code/Artifact Sync

- **Never block the terminal** on server startups, multi-prompt benchmarks, or
  profilers: launch them in the background or `tmux` with logs redirected to a
  file (`> /tmp/job.log 2>&1 &`), then inspect status with `ps`, `tail`, or
  `grep`.
- **Use a private Git repository as the sync bus** when container egress to the
  Git host is available: commit and `git push` scripts/patches locally, run
  `git pull && bash ...` in the container, and push large logs or reports back
  instead of pasting scripts or relying on terminal scrollback.
- **Avoid secrets in terminal history**: never echo tokens, passwords, or
  private credentials in commands sent through `ttyd`.

## 4. Container Hygiene (Pair with `ascend-container-ssh`)

Once shell execution works on `p2`, follow `ascend-container-ssh` Sections 2–3
for Ascend/cloud containers:
- Probe real cgroup CPU quota (`cpu.cfs_quota_us / cpu.cfs_period_us`, since
  `nproc` may report `1`), RAM, disk mounts, NPU topology (`npu-smi info`),
  and actual Python/CANN paths.
- Redirect heavy caches/logs off `/` onto large writable volumes.
- Keep `.sh`/`.py` pure LF and gate shared-host noise before/after benchmarks.
