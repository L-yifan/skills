#!/usr/bin/env python3
"""Persistent single-connection SSH multiplexer for remote Ascend compute containers on Windows.

Maintains one long-lived Git-for-Windows `ssh.exe` session running a stdin/stdout JSON loop
on the remote container so consecutive commands reuse the same SSH tunnel and remote Python
worker without re-handshaking.
"""

from __future__ import annotations

import argparse
import base64
import collections
import ctypes
import hashlib
import json
import os
import secrets
import shlex
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

DEFAULT_GIT_SSH = r"C:\Program Files\Git\usr\bin\ssh.exe"
_ENV_STATE_DIR = os.environ.get("SSH_MUX_STATE_DIR", "").strip()
STATE_DIR = Path(_ENV_STATE_DIR) if _ENV_STATE_DIR else (Path(os.environ.get("TEMP", tempfile.gettempdir())) / "ascend_ssh_mux")
PENDING_TARGET_FILE = STATE_DIR / "pending_target.json"
STATE_FILE = STATE_DIR / "state.json"
DAEMON_LOG_FILE = STATE_DIR / "daemon.log"
FRAME_PREFIX = "__SSH_MUX_FRAME__:"

# Self-contained remote worker loop; avoids quoting issues when serialized as base64.
REMOTE_LOOP_CODE = r"""
import base64
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

FRAME_PREFIX = "__SSH_MUX_FRAME__:"


def send_frame(payload: dict) -> None:
    line = FRAME_PREFIX + json.dumps(payload, ensure_ascii=True)
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def run_shell_command(cmd: str, cwd: str | None, timeout: float) -> tuple[int, bytes, bytes]:
    if os.name == "nt":
        proc = subprocess.run(
            cmd,
            shell=True,
            cwd=cwd or None,
            capture_output=True,
            timeout=timeout,
        )
    else:
        proc = subprocess.run(
            ["bash", "-lc", cmd],
            cwd=cwd or None,
            capture_output=True,
            timeout=timeout,
        )
    return proc.returncode, proc.stdout, proc.stderr


def main() -> None:
    send_frame({"ready": True, "pid": os.getpid(), "host": socket.gethostname()})
    while True:
        raw = sys.stdin.readline()
        if not raw:
            break
        raw = raw.strip()
        if not raw:
            continue
        req_id = None
        try:
            req = json.loads(raw)
            req_id = req.get("id")
            op = req.get("op")
            if op == "ping":
                send_frame(
                    {
                        "id": req_id,
                        "ok": True,
                        "pid": os.getpid(),
                        "host": socket.gethostname(),
                    }
                )
            elif op == "exec":
                cmd = req.get("cmd", "")
                cwd = req.get("cwd")
                timeout = float(req.get("timeout", 300.0))
                t0 = time.monotonic()
                try:
                    rc, out_b, err_b = run_shell_command(cmd, cwd, timeout)
                except subprocess.TimeoutExpired as exc:
                    rc = 124
                    out_b = exc.stdout or b""
                    err_b = (exc.stderr or b"") + f"\n[ssh_mux] command timed out after {timeout}s\n".encode("utf-8")
                except Exception as exc:
                    rc = 1
                    out_b = b""
                    err_b = f"[ssh_mux] exec exception: {exc}\n".encode("utf-8")
                elapsed = round(time.monotonic() - t0, 3)
                send_frame(
                    {
                        "id": req_id,
                        "ok": True,
                        "rc": rc,
                        "stdout_b64": base64.b64encode(out_b).decode("ascii"),
                        "stderr_b64": base64.b64encode(err_b).decode("ascii"),
                        "elapsed_s": elapsed,
                        "pid": os.getpid(),
                    }
                )
            elif op == "put":
                target = Path(req["path"])
                target.parent.mkdir(parents=True, exist_ok=True)
                data = base64.b64decode(req["data_b64"].encode("ascii"))
                target.write_bytes(data)
                mode = req.get("mode")
                if mode is not None and os.name != "nt":
                    os.chmod(target, int(str(mode), 8))
                send_frame({"id": req_id, "ok": True, "bytes": len(data), "pid": os.getpid()})
            elif op == "get":
                src = Path(req["path"])
                data = src.read_bytes()
                send_frame(
                    {
                        "id": req_id,
                        "ok": True,
                        "data_b64": base64.b64encode(data).decode("ascii"),
                        "bytes": len(data),
                        "pid": os.getpid(),
                    }
                )
            elif op == "exit":
                send_frame({"id": req_id, "ok": True, "pid": os.getpid()})
                break
            else:
                send_frame({"id": req_id, "ok": False, "error": f"unknown op: {op}"})
        except Exception as exc:
            send_frame({"id": req_id, "ok": False, "error": str(exc)})


if __name__ == "__main__":
    main()
""".lstrip()


def ensure_utf8_stdio() -> None:
    """Reconfigure stdout/stderr to UTF-8 with replacement on Windows consoles."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def ensure_state_dir() -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)


def write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    ensure_state_dir()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def find_ssh_binary() -> str:
    if Path(DEFAULT_GIT_SSH).is_file():
        return DEFAULT_GIT_SSH
    resolved = shutil.which("ssh")
    if resolved:
        return resolved
    raise FileNotFoundError("Could not find Git for Windows ssh.exe or any ssh binary on PATH.")


def to_msys_path(win_path: Path) -> str:
    """Convert C:\\Users\\foo\\bar -> /c/Users/foo/bar for MSYS2 Git ssh.exe."""
    raw = str(win_path.resolve()).replace("\\", "/")
    if len(raw) >= 2 and raw[1] == ":":
        return f"/{raw[0].lower()}{raw[2:]}"
    return raw


def read_clipboard_text() -> str:
    """Read UTF-16 text from Win32 clipboard safely on 64-bit Python, with PowerShell fallback."""
    if os.name == "nt":
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

            user32.OpenClipboard.argtypes = [ctypes.c_void_p]
            user32.OpenClipboard.restype = ctypes.c_int
            user32.IsClipboardFormatAvailable.argtypes = [ctypes.c_uint]
            user32.IsClipboardFormatAvailable.restype = ctypes.c_int
            user32.GetClipboardData.argtypes = [ctypes.c_uint]
            user32.GetClipboardData.restype = ctypes.c_void_p
            user32.CloseClipboard.argtypes = []
            user32.CloseClipboard.restype = ctypes.c_int

            kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
            kernel32.GlobalLock.restype = ctypes.c_void_p
            kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
            kernel32.GlobalUnlock.restype = ctypes.c_int

            cf_unicode_text = 13
            for _ in range(5):
                if user32.OpenClipboard(None):
                    try:
                        if not user32.IsClipboardFormatAvailable(cf_unicode_text):
                            return ""
                        handle = user32.GetClipboardData(cf_unicode_text)
                        if not handle:
                            return ""
                        ptr = kernel32.GlobalLock(handle)
                        if not ptr:
                            return ""
                        try:
                            return ctypes.wstring_at(ptr)
                        finally:
                            kernel32.GlobalUnlock(handle)
                    finally:
                        user32.CloseClipboard()
                time.sleep(0.05)
        except Exception:
            pass

    proc = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-Command",
            "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; Get-Clipboard -Raw",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Failed to read clipboard: {proc.stderr.strip()}")
    return proc.stdout


def parse_ssh_command(raw_cmd: str) -> tuple[list[str], dict[str, str]]:
    """Strip leading ssh/ssh.exe and interactive TTY flags, returning sanitized display metadata."""
    cleaned = raw_cmd.strip()
    if not cleaned:
        raise ValueError("Empty SSH command.")
    tokens = shlex.split(cleaned, posix=True)
    if not tokens:
        raise ValueError("Failed to parse SSH command tokens.")

    head_name = Path(tokens[0]).name.lower()
    if head_name in ("ssh", "ssh.exe"):
        tokens = tokens[1:]

    filtered: list[str] = []
    port = "22"
    target_token = ""
    skip_next = False
    value_flags = {
        "-b", "-c", "-D", "-E", "-e", "-F", "-I", "-i", "-J",
        "-L", "-l", "-m", "-O", "-o", "-p", "-Q", "-R", "-S", "-W", "-w",
    }
    for idx, tok in enumerate(tokens):
        if skip_next:
            skip_next = False
            if idx > 0 and tokens[idx - 1] == "-p":
                port = tok
            filtered.append(tok)
            continue
        if tok in ("-t", "-tt"):
            continue
        if tok in value_flags:
            filtered.append(tok)
            skip_next = True
            continue
        if tok.startswith("-p") and len(tok) > 2:
            port = tok[2:]
        filtered.append(tok)
        if not tok.startswith("-") and not target_token:
            target_token = tok

    if not target_token:
        raise ValueError("Could not identify SSH destination host in command.")

    if "@" in target_token:
        user_part, host_part = target_token.split("@", 1)
        masked_user = (user_part[:4] + "***") if len(user_part) > 4 else "***"
        masked_dest = f"{masked_user}@{host_part}"
    else:
        host_part = target_token
        masked_dest = host_part

    return filtered, {"host": host_part, "port": port, "masked_dest": masked_dest}


def build_remote_launch_cmd() -> str:
    return "bash -s"


def build_stdin_bootstrap_line(py_override: str | None = None) -> bytes:
    b64 = base64.b64encode(REMOTE_LOOP_CODE.encode("utf-8")).decode("ascii")
    if py_override:
        py_sel = f'PY={shlex.quote(py_override)}'
    else:
        py_sel = 'PY=$(command -v python3 || ls /usr/local/python*/bin/python3 2>/dev/null | head -n 1)'
    line = (
        f'{py_sel}; '
        '[ -n "$PY" ] || { echo NO_PYTHON3 >&2; exit 127; }; '
        f'exec "$PY" -u -c "import base64; exec(base64.b64decode(\'{b64}\').decode())"\n'
    )
    return line.encode("utf-8")


class PersistentSSHTransport:
    """Owns the single long-lived ssh.exe (or local mock) child process and serializes RPCs."""

    def __init__(self, proc: subprocess.Popen[bytes], ssh_pid: int, mode: str) -> None:
        self.proc = proc
        self.ssh_pid = ssh_pid
        self.mode = mode
        self.lock = threading.Lock()
        self.cmd_count = 0
        self.remote_pid: int | None = None
        self.remote_host: str = ""
        self.connected_at: str = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        self.stderr_tail: collections.deque[str] = collections.deque(maxlen=80)
        self.banner_tail: collections.deque[str] = collections.deque(maxlen=40)
        self._closed = False
        self._stderr_thread = threading.Thread(target=self._drain_stderr, daemon=True)
        self._stderr_thread.start()

    def _drain_stderr(self) -> None:
        assert self.proc.stderr is not None
        for raw_line in iter(self.proc.stderr.readline, b""):
            text = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
            if text:
                self.stderr_tail.append(text)

    def _read_next_frame(self, timeout: float | None = None) -> dict[str, Any]:
        assert self.proc.stdout is not None
        deadline = (time.monotonic() + timeout) if timeout is not None else None
        while True:
            if deadline is not None and time.monotonic() > deadline:
                raise TimeoutError("Timed out waiting for remote ssh_mux frame.")
            raw_line = self.proc.stdout.readline()
            if not raw_line:
                try:
                    self.proc.wait(timeout=3.0)
                except Exception:
                    pass
                self._stderr_thread.join(timeout=2.0)
                rc = self.proc.poll()
                err_ctx = " | ".join(list(self.stderr_tail)[-20:])
                raise RuntimeError(
                    f"SSH transport closed unexpectedly (rc={rc}). stderr={err_ctx}"
                )
            line = raw_line.decode("utf-8", errors="replace").strip()
            if line.startswith(FRAME_PREFIX):
                payload_text = line[len(FRAME_PREFIX):]
                return json.loads(payload_text)
            if line:
                self.banner_tail.append(line)

    def wait_for_initial_ready(self, timeout: float = 35.0) -> dict[str, Any]:
        result: dict[str, Any] = {}
        err: list[BaseException] = []

        def _reader() -> None:
            try:
                while True:
                    frame = self._read_next_frame()
                    if frame.get("ready"):
                        result.update(frame)
                        return
            except BaseException as exc:
                err.append(exc)

        t = threading.Thread(target=_reader, daemon=True)
        t.start()
        t.join(timeout=timeout)
        if t.is_alive():
            self.terminate()
            err_ctx = " | ".join(list(self.stderr_tail)[-10:])
            raise TimeoutError(f"SSH handshake/remote python start timed out after {timeout}s. stderr={err_ctx}")
        if err:
            raise err[0]
        self.remote_pid = int(result["pid"])
        self.remote_host = str(result.get("host", ""))
        return result

    def rpc(self, req: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            if self._closed or self.proc.poll() is not None:
                raise RuntimeError("Persistent SSH session is already disconnected.")
            req_id = secrets.token_hex(8)
            req_payload = dict(req)
            req_payload["id"] = req_id
            assert self.proc.stdin is not None
            raw_bytes = (json.dumps(req_payload, ensure_ascii=True) + "\n").encode("utf-8")
            self.proc.stdin.write(raw_bytes)
            self.proc.stdin.flush()

            while True:
                frame = self._read_next_frame()
                if frame.get("id") == req_id:
                    if req.get("op") == "exec":
                        self.cmd_count += 1
                    frame["ssh_pid"] = self.ssh_pid
                    frame["cmd_seq"] = self.cmd_count
                    return frame

    def terminate(self) -> None:
        self._closed = True
        try:
            if self.proc.poll() is None and self.proc.stdin is not None:
                try:
                    self.proc.stdin.write((json.dumps({"id": "bye", "op": "exit"}) + "\n").encode("utf-8"))
                    self.proc.stdin.flush()
                    self.proc.wait(timeout=2.0)
                except Exception:
                    pass
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=3.0)
                except Exception:
                    self.proc.kill()
        except Exception:
            pass


class _MuxTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], handler_cls: Any, ctx: dict[str, Any]) -> None:
        self.ctx = ctx
        super().__init__(server_address, handler_cls)


class _MuxRequestHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        ctx = self.server.ctx  # type: ignore[attr-defined]
        transport: PersistentSSHTransport = ctx["transport"]
        token: str = ctx["token"]
        stop_event: threading.Event = ctx["stop_event"]
        raw = self.rfile.readline()
        if not raw:
            return
        try:
            msg = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            self._reply({"ok": False, "error": f"invalid request json: {exc}"})
            return

        if not secrets.compare_digest(str(msg.get("token", "")), token):
            self._reply({"ok": False, "error": "unauthorized"})
            return

        action = msg.get("action")
        try:
            if action == "status":
                alive = transport.proc.poll() is None
                resp = {
                    "ok": True,
                    "status": "ready" if alive else "disconnected",
                    "mode": transport.mode,
                    "daemon_pid": os.getpid(),
                    "ssh_pid": transport.ssh_pid,
                    "remote_pid": transport.remote_pid,
                    "remote_host": transport.remote_host,
                    "connected_at": transport.connected_at,
                    "cmd_count": transport.cmd_count,
                }
                if alive:
                    ping = transport.rpc({"op": "ping"})
                    resp["remote_pid"] = ping.get("pid", transport.remote_pid)
                self._reply(resp)
            elif action == "close":
                self._reply({"ok": True, "closed": True})
                stop_event.set()
            elif action in ("exec", "put", "get"):
                resp = transport.rpc(msg["payload"])
                self._reply(resp)
            else:
                self._reply({"ok": False, "error": f"unknown action: {action}"})
        except Exception as exc:
            self._reply({"ok": False, "error": str(exc)})
            if transport.proc.poll() is not None:
                stop_event.set()

    def _reply(self, payload: dict[str, Any]) -> None:
        self.wfile.write((json.dumps(payload, ensure_ascii=True) + "\n").encode("utf-8"))
        self.wfile.flush()


def cmd_stage_cmd(args: argparse.Namespace) -> int:
    raw = args.cmd if args.cmd is not None else read_clipboard_text()
    ssh_args, meta = parse_ssh_command(raw)
    cmd_fp = hashlib.sha256(" ".join(ssh_args).encode("utf-8")).hexdigest()[:8]
    write_json_atomic(
        PENDING_TARGET_FILE,
        {
            "ssh_args": ssh_args,
            "meta": meta,
            "cmd_fp": cmd_fp,
            "staged_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        },
    )
    print(f"STAGED: dest={meta['masked_dest']} port={meta['port']} args_count={len(ssh_args)} cmd_fp={cmd_fp}")
    return 0


def cmd_daemon(args: argparse.Namespace) -> int:
    ensure_state_dir()
    askpass_file: Path | None = None
    password_val = ""
    transport: PersistentSSHTransport | None = None

    write_json_atomic(
        STATE_FILE,
        {
            "status": "connecting",
            "daemon_pid": os.getpid(),
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        },
    )

    try:
        git_bash = r"C:\Program Files\Git\usr\bin\bash.exe"
        if args.mock_local:
            if Path(git_bash).is_file():
                bootstrap_bytes = build_stdin_bootstrap_line(to_msys_path(Path(sys.executable)))
                proc = subprocess.Popen(
                    [git_bash, "-s"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    bufsize=0,
                )
            else:
                bootstrap_bytes = base64.b64encode(REMOTE_LOOP_CODE.encode("utf-8")) + b"\n"
                proc = subprocess.Popen(
                    [sys.executable, "-u", "-c", "import base64,sys;exec(base64.b64decode(sys.stdin.readline()).decode())"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    bufsize=0,
                )
            transport = PersistentSSHTransport(proc, proc.pid, mode="mock_local")
        else:
            if not PENDING_TARGET_FILE.is_file():
                raise FileNotFoundError("No staged SSH command found. Run stage-cmd first.")
            staged = read_json(PENDING_TARGET_FILE)
            ssh_args = list(staged["ssh_args"])

            if not args.no_password:
                if args.pass_env:
                    password_val = os.environ.get(args.pass_env, "")
                else:
                    password_val = read_clipboard_text()
                password_val = password_val.rstrip("\r\n")
                if not password_val:
                    raise ValueError("Clipboard/env password is empty.")

            ssh_bin = find_ssh_binary()
            env = os.environ.copy()
            env["MSYS_NO_PATHCONV"] = "1"
            if password_val:
                askpass_file = STATE_DIR / f"askpass_{os.getpid()}.sh"
                askpass_file.write_bytes(
                    b"#!/bin/sh\n"
                    b"case \"$1\" in\n"
                    b"  *yes/no*|*fingerprint*|*continue*) printf 'yes\\n' ;;\n"
                    b"  *) printf '%s\\n' \"$HIDEVLAB_SSH_PASS\" ;;\n"
                    b"esac\n"
                )
                env["DISPLAY"] = "dummy:0"
                env["SSH_ASKPASS"] = to_msys_path(askpass_file)
                env["SSH_ASKPASS_REQUIRE"] = "force"
                env["HIDEVLAB_SSH_PASS"] = password_val

            ssh_cmd = [
                ssh_bin,
                "-T",
                "-o", "BatchMode=no",
                "-o", "StrictHostKeyChecking=no",
                "-o", "UserKnownHostsFile=/dev/null",
                "-o", "ServerAliveInterval=25",
                "-o", "ServerAliveCountMax=3",
                "-o", "TCPKeepAlive=yes",
                "-o", "ConnectTimeout=25",
                "-o", "NumberOfPasswordPrompts=3",
                *ssh_args,
                build_remote_launch_cmd(),
            ]
            bootstrap_bytes = build_stdin_bootstrap_line()
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.Popen(
                ssh_cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                bufsize=0,
                creationflags=creationflags,
            )
            transport = PersistentSSHTransport(proc, proc.pid, mode="git_ssh")

        try:
            assert proc.stdin is not None
            proc.stdin.write(bootstrap_bytes)
            proc.stdin.flush()
        except BrokenPipeError:
            pass

        ready_info = transport.wait_for_initial_ready(timeout=args.connect_timeout)
    except Exception as exc:
        write_json_atomic(
            STATE_FILE,
            {
                "status": "error",
                "daemon_pid": os.getpid(),
                "error": str(exc),
                "stderr_tail": list(transport.stderr_tail)[-10:] if transport else [],
                "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            },
        )
        if transport is not None:
            transport.terminate()
        print(f"DAEMON_ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        password_val = ""
        os.environ.pop("HIDEVLAB_SSH_PASS", None)
        if askpass_file is not None and askpass_file.exists():
            try:
                askpass_file.unlink()
            except Exception:
                pass

    token = secrets.token_hex(32)
    stop_event = threading.Event()
    ctx = {"transport": transport, "token": token, "stop_event": stop_event}
    server = _MuxTCPServer(("127.0.0.1", 0), _MuxRequestHandler, ctx)
    port = server.server_address[1]

    serve_thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.25}, daemon=True)
    serve_thread.start()

    write_json_atomic(
        STATE_FILE,
        {
            "status": "ready",
            "mode": transport.mode,
            "host": "127.0.0.1",
            "port": port,
            "token": token,
            "daemon_pid": os.getpid(),
            "ssh_pid": transport.ssh_pid,
            "remote_pid": ready_info.get("pid"),
            "remote_host": ready_info.get("host", ""),
            "connected_at": transport.connected_at,
        },
    )

    try:
        while not stop_event.is_set():
            if transport.proc.poll() is not None:
                break
            stop_event.wait(0.5)
    finally:
        final_rc = transport.proc.poll()
        transport.terminate()
        server.shutdown()
        server.server_close()
        write_json_atomic(
            STATE_FILE,
            {
                "status": "closed" if stop_event.is_set() else "disconnected",
                "daemon_pid": os.getpid(),
                "ssh_pid": transport.ssh_pid,
                "remote_pid": transport.remote_pid,
                "cmd_count": transport.cmd_count,
                "exit_code": final_rc,
                "stderr_tail": list(transport.stderr_tail)[-10:],
                "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            },
        )
    return 0


def client_call(action: str, payload: dict[str, Any] | None = None, timeout: float = 360.0) -> dict[str, Any]:
    if not STATE_FILE.is_file():
        raise RuntimeError("No active ssh_mux session (state.json missing).")
    state = read_json(STATE_FILE)
    if state.get("status") != "ready":
        raise RuntimeError(f"ssh_mux session is not ready: status={state.get('status')} error={state.get('error', '')}")
    import socket

    req = {"token": state["token"], "action": action}
    if payload is not None:
        req["payload"] = payload

    with socket.create_connection((state["host"], int(state["port"])), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall((json.dumps(req, ensure_ascii=True) + "\n").encode("utf-8"))
        chunks: list[bytes] = []
        while True:
            buf = sock.recv(65536)
            if not buf:
                break
            chunks.append(buf)
            if b"\n" in buf:
                break
    raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
    if not raw:
        raise RuntimeError("Empty response from ssh_mux daemon.")
    return json.loads(raw.splitlines()[0])


def cmd_wait_ready(args: argparse.Namespace) -> int:
    deadline = time.monotonic() + args.timeout
    while time.monotonic() < deadline:
        if STATE_FILE.is_file():
            state = read_json(STATE_FILE)
            st = state.get("status")
            if st == "ready":
                print(
                    f"READY: mode={state.get('mode')} ssh_pid={state.get('ssh_pid')} "
                    f"remote_pid={state.get('remote_pid')} host={state.get('remote_host')}"
                )
                return 0
            if st in ("error", "disconnected", "closed"):
                print(f"FAILED: status={st} error={state.get('error', '')} stderr={state.get('stderr_tail', [])}", file=sys.stderr)
                return 1
        time.sleep(0.25)
    print(f"TIMEOUT waiting {args.timeout}s for ssh_mux ready.", file=sys.stderr)
    return 1


def cmd_status(_args: argparse.Namespace) -> int:
    try:
        resp = client_call("status", timeout=15.0)
        print(json.dumps(resp, ensure_ascii=False))
        return 0 if resp.get("ok") else 1
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1


def cmd_exec(args: argparse.Namespace) -> int:
    cmd_parts = list(args.command)
    if cmd_parts and cmd_parts[0] == "--":
        cmd_parts = cmd_parts[1:]
    if args.script_stdin and args.script_file:
        print("Cannot combine --script-stdin and --script-file.", file=sys.stderr)
        return 2
    if args.script_stdin or args.script_file:
        if cmd_parts:
            print("Cannot combine positional command with --script-stdin/--script-file.", file=sys.stderr)
            return 2
        if args.script_stdin:
            script_text = sys.stdin.read()
        else:
            script_text = Path(args.script_file).read_text(encoding="utf-8-sig")
        script_text = script_text.lstrip("\ufeff").replace("\r\n", "\n")
        if not script_text.strip():
            print("Empty script.", file=sys.stderr)
            return 2
        b64 = base64.b64encode(script_text.encode("utf-8")).decode("ascii")
        cmd_str = f"echo {b64}| base64 -d | {args.interpreter}"
    else:
        cmd_str = " ".join(cmd_parts).strip()
        if not cmd_str:
            print("Empty command.", file=sys.stderr)
            return 2
    resp = client_call(
        "exec",
        {"op": "exec", "cmd": cmd_str, "cwd": args.cwd, "timeout": args.timeout},
        timeout=args.timeout + 30.0,
    )
    if not resp.get("ok"):
        print(f"[ssh_mux error] {resp.get('error')}", file=sys.stderr)
        return 1
    out_text = base64.b64decode(resp["stdout_b64"]).decode("utf-8", errors="replace")
    err_text = base64.b64decode(resp["stderr_b64"]).decode("utf-8", errors="replace")
    if out_text:
        sys.stdout.write(out_text)
        if not out_text.endswith("\n"):
            sys.stdout.write("\n")
    if err_text:
        sys.stderr.write(err_text)
        if not err_text.endswith("\n"):
            sys.stderr.write("\n")
    if args.show_meta:
        print(
            f"[ssh_mux meta] ssh_pid={resp.get('ssh_pid')} remote_pid={resp.get('pid')} "
            f"cmd_seq={resp.get('cmd_seq')} rc={resp.get('rc')} elapsed_s={resp.get('elapsed_s')}",
            file=sys.stderr,
        )
    return int(resp["rc"])


def cmd_put(args: argparse.Namespace) -> int:
    data = Path(args.local_path).read_bytes()
    if args.lf:
        data = data.replace(b"\r\n", b"\n")
    resp = client_call(
        "put",
        {
            "op": "put",
            "path": args.remote_path,
            "data_b64": base64.b64encode(data).decode("ascii"),
            "mode": args.mode,
        },
        timeout=120.0,
    )
    if not resp.get("ok"):
        print(f"PUT_ERROR: {resp.get('error')}", file=sys.stderr)
        return 1
    print(f"PUT_OK: {args.local_path} -> {args.remote_path} ({resp.get('bytes')} bytes, remote_pid={resp.get('pid')})")
    return 0


def cmd_get(args: argparse.Namespace) -> int:
    resp = client_call("get", {"op": "get", "path": args.remote_path}, timeout=120.0)
    if not resp.get("ok"):
        print(f"GET_ERROR: {resp.get('error')}", file=sys.stderr)
        return 1
    data = base64.b64decode(resp["data_b64"].encode("ascii"))
    dst = Path(args.local_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(data)
    print(f"GET_OK: {args.remote_path} -> {args.local_path} ({len(data)} bytes, remote_pid={resp.get('pid')})")
    return 0


def cmd_get_many(args: argparse.Namespace) -> int:
    pairs: list[tuple[str, Path]] = []
    for item in args.mappings:
        if "::" not in item:
            print(f"GET_MANY_ERROR: invalid mapping '{item}', expected remote_path::local_path", file=sys.stderr)
            return 2
        remote_p, local_p = item.split("::", 1)
        if not remote_p.strip() or not local_p.strip():
            print(f"GET_MANY_ERROR: empty path in mapping '{item}'", file=sys.stderr)
            return 2
        pairs.append((remote_p, Path(local_p)))
    for remote_p, dst in pairs:
        resp = client_call("get", {"op": "get", "path": remote_p}, timeout=120.0)
        if not resp.get("ok"):
            print(f"GET_ERROR ({remote_p}): {resp.get('error')}", file=sys.stderr)
            return 1
        data = base64.b64decode(resp["data_b64"].encode("ascii"))
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)
        print(f"GET_OK: {remote_p} -> {dst} ({len(data)} bytes, remote_pid={resp.get('pid')})")
    return 0


def cmd_close(_args: argparse.Namespace) -> int:
    resp = client_call("close", timeout=15.0)
    print(json.dumps(resp, ensure_ascii=False))
    return 0 if resp.get("ok") else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Persistent single-connection SSH multiplexer.")
    sub = parser.add_subparsers(dest="subcmd", required=True)

    p_stage = sub.add_parser("stage-cmd", help="Parse and stage SSH command from clipboard or --cmd.")
    p_stage.add_argument("--cmd", default=None, help="Explicit SSH command string (default: read clipboard).")
    p_stage.set_defaults(func=cmd_stage_cmd)

    p_daemon = sub.add_parser("daemon", help="Run persistent SSH transport daemon.")
    p_daemon.add_argument("--pass-from-clipboard", action="store_true", help="Read password from Windows clipboard (default).")
    p_daemon.add_argument("--pass-env", default=None, help="Read password from named environment variable.")
    p_daemon.add_argument("--no-password", action="store_true", help="Connect without SSH_ASKPASS.")
    p_daemon.add_argument("--mock-local", action="store_true", help="Run remote worker loop locally for self-testing.")
    p_daemon.add_argument("--connect-timeout", type=float, default=35.0, help="Handshake timeout in seconds.")
    p_daemon.set_defaults(func=cmd_daemon)

    p_wait = sub.add_parser("wait-ready", help="Wait until daemon reaches ready state.")
    p_wait.add_argument("--timeout", type=float, default=40.0)
    p_wait.set_defaults(func=cmd_wait_ready)

    p_status = sub.add_parser("status", help="Inspect current persistent SSH session.")
    p_status.set_defaults(func=cmd_status)

    p_exec = sub.add_parser("exec", help="Execute a shell command or script over the persistent SSH session.")
    p_exec.add_argument("--cwd", default=None, help="Remote working directory.")
    p_exec.add_argument("--timeout", type=float, default=600.0, help="Command timeout in seconds (default 600).")
    p_exec.add_argument("--show-meta", action="store_true", help="Print ssh_pid/remote_pid/cmd_seq/elapsed to stderr.")
    p_exec.add_argument("--script-stdin", action="store_true", help="Read script from stdin, normalize LF, and pipe via base64.")
    p_exec.add_argument("--script-file", default=None, help="Read local script file, normalize LF, and pipe via base64.")
    p_exec.add_argument("--interpreter", default="bash", help="Interpreter for --script-stdin/--script-file (default: bash).")
    p_exec.add_argument("command", nargs=argparse.REMAINDER, help="Command to execute remotely.")
    p_exec.set_defaults(func=cmd_exec)

    p_put = sub.add_parser("put", help="Upload a file over the persistent SSH channel.")
    p_put.add_argument("local_path")
    p_put.add_argument("remote_path")
    p_put.add_argument("--mode", default=None, help="Optional octal chmod mode on remote (e.g. 755).")
    p_put.add_argument("--lf", action="store_true", help="Normalize CRLF to LF before uploading.")
    p_put.set_defaults(func=cmd_put)

    p_get = sub.add_parser("get", help="Download a file over the persistent SSH channel.")
    p_get.add_argument("remote_path")
    p_get.add_argument("local_path")
    p_get.set_defaults(func=cmd_get)

    p_get_many = sub.add_parser("get-many", help="Batch download remote_path::local_path pairs over the persistent SSH channel.")
    p_get_many.add_argument("mappings", nargs="+", help="Pairs formatted as remote_path::local_path.")
    p_get_many.set_defaults(func=cmd_get_many)

    p_close = sub.add_parser("close", help="Gracefully close the persistent SSH daemon.")
    p_close.set_defaults(func=cmd_close)

    return parser


def main() -> int:
    ensure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
