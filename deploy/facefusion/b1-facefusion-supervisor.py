#!/usr/bin/env python3
"""Fixed-function lifecycle supervisor for B1-managed FaceFusion 3.8.3."""

from __future__ import annotations

import hmac
import json
import os
import pwd
import re
import shutil
import signal
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


RUNTIME = "lan-facefusion-worker"
VERSION = "3.8.3"
SUPERVISOR_VERSION = "0.3.1"
STALL_SECONDS = 900
UPSTREAM_COMMIT = "435521dca8f98dee15fe67abadea6fc4a579f095"
TOKEN_FILE = Path(os.getenv("B1_RUNTIME_CONTROL_TOKEN_FILE", "/run/secrets/runtime_control_token"))
CONTROL_LISTEN = os.getenv("B1_FACEFUSION_SUPERVISOR_LISTEN", "0.0.0.0")
CONTROL_PORT = int(os.getenv("B1_FACEFUSION_SUPERVISOR_PORT", "8090"))
FACEFUSION_URL = os.getenv("B1_FACEFUSION_INTERNAL_URL", "http://127.0.0.1:7860").rstrip("/")
MAX_BODY_BYTES = int(os.getenv("B1_FACEFUSION_SUPERVISOR_MAX_BODY_BYTES", "8192"))
START_TIMEOUT_SECONDS = float(os.getenv("B1_FACEFUSION_START_TIMEOUT_SECONDS", "600"))
STOP_TIMEOUT_SECONDS = float(os.getenv("B1_FACEFUSION_STOP_TIMEOUT_SECONDS", "45"))
MAX_LEASE_HORIZON_SECONDS = float(os.getenv("B1_FACEFUSION_MAX_LEASE_HORIZON_SECONDS", "300"))
LEASE_POLL_SECONDS = max(0.5, float(os.getenv("B1_FACEFUSION_LEASE_POLL_SECONDS", "2")))
CHILD_USER = os.getenv("B1_FACEFUSION_CHILD_USER", "ubuntu")
CHILD_COMMAND = (
    "python",
    "/facefusion/facefusion.py",
    "run",
    "--execution-providers",
    "cuda",
    "--ui-layouts",
    "default",
    "--temp-path",
    "/data/temp",
    "--jobs-path",
    "/data/jobs",
    "--output-path",
    "/data/output",
    "--video-memory-strategy",
    "strict",
)
FORBIDDEN_PAYLOAD_FIELDS = {"argv", "command", "cwd", "executable", "path", "script"}


def read_token() -> str:
    try:
        return TOKEN_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def authorized(value: str | None) -> bool:
    expected = read_token()
    supplied = value or ""
    if supplied.lower().startswith("bearer "):
        supplied = supplied[7:].strip()
    return bool(expected and hmac.compare_digest(supplied, expected))


def utc_now() -> datetime:
    return datetime.now(tz=UTC)


def parse_lease_deadline(value: Any, *, now: datetime | None = None) -> float:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("lease_expires_at_required")
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("lease_expires_at_invalid") from exc
    if parsed.tzinfo is None:
        raise ValueError("lease_expires_at_timezone_required")
    horizon = (parsed.astimezone(UTC) - (now or utc_now())).total_seconds()
    if horizon <= 0:
        raise ValueError("lease_expired")
    if horizon > MAX_LEASE_HORIZON_SECONDS:
        raise ValueError("lease_horizon_too_large")
    return time.time() + horizon


def request_ready(timeout: float = 5.0) -> bool:
    try:
        with urllib.request.urlopen(f"{FACEFUSION_URL}/", timeout=timeout) as response:
            return int(response.status) < 500
    except urllib.error.HTTPError as exc:
        return int(exc.code) < 500
    except OSError:
        return False


def gpu_metrics() -> dict[str, Any]:
    command = [
        "nvidia-smi",
        "--query-gpu=index,uuid,name,memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu,power.draw,power.limit",
        "--format=csv,noheader,nounits",
    ]
    try:
        completed = subprocess.run(command, check=False, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"available": False, "error": exc.__class__.__name__, "devices": []}
    if completed.returncode != 0:
        return {"available": False, "error": "nvidia_smi_failed", "devices": []}
    devices: list[dict[str, Any]] = []
    for raw_line in completed.stdout.splitlines():
        fields = [field.strip() for field in raw_line.split(",")]
        if len(fields) != 10:
            continue
        try:
            devices.append(
                {
                    "index": int(fields[0]),
                    "uuid": fields[1],
                    "name": fields[2],
                    "memory_total_mib": int(float(fields[3])),
                    "memory_used_mib": int(float(fields[4])),
                    "memory_free_mib": int(float(fields[5])),
                    "utilization_gpu_percent": float(fields[6]),
                    "temperature_c": float(fields[7]),
                    "power_draw_w": float(fields[8]),
                    "power_limit_w": float(fields[9]),
                }
            )
        except ValueError:
            continue
    return {"available": bool(devices), "devices": devices}


def memory_metrics() -> dict[str, Any]:
    values: list[int | None] = []
    for path in (Path("/sys/fs/cgroup/memory.current"), Path("/sys/fs/cgroup/memory.peak")):
        try:
            values.append(int(path.read_text(encoding="utf-8").strip()))
        except (OSError, ValueError):
            values.append(None)
    return {"available": values[0] is not None, "used_bytes": values[0], "peak_bytes": values[1]}


class FaceFusionProcessSupervisor:
    def __init__(self, command: tuple[str, ...] = CHILD_COMMAND, *, child_user: str = CHILD_USER) -> None:
        if tuple(command) != CHILD_COMMAND:
            raise ValueError("supervisor command is fixed")
        account = pwd.getpwnam(child_user)
        self.command = tuple(command)
        self.child_uid = account.pw_uid
        self.child_gid = account.pw_gid
        self.lock = threading.RLock()
        self.process: subprocess.Popen[bytes] | None = None
        self.progress_socket: socket.socket | None = None
        self.session = ""
        self.render_count = 0
        self.last_progress = 0.0
        self.desired_state = "suspended"
        self.lease_deadline_epoch: float | None = None
        self.last_exit_code: int | None = None
        self.last_transition_at = time.time()
        self.last_error = ""
        self.closed = threading.Event()
        self.monitor = threading.Thread(target=self._monitor_lease, name="b1-facefusion-lease-monitor", daemon=True)
        self.monitor.start()

    def _reset_render_locked(self) -> None:
        if self.progress_socket is not None:
            self.progress_socket.close()
        self.progress_socket = None
        self.session = ""
        self.render_count = 0
        self.last_progress = 0.0

    def _render_locked(self) -> dict[str, Any]:
        if self.progress_socket is not None:
            for _ in range(128):
                try:
                    data = self.progress_socket.recv(16)
                except BlockingIOError:
                    break
                if data.isdigit() and len(data) <= 5:
                    self.render_count = int(data)
                    self.last_progress = time.monotonic()
        age = time.monotonic() - self.last_progress if self.render_count else 0
        return {"active": self.render_count > 0, "progress_age_seconds": round(age, 2),
                "stalled": age >= STALL_SECONDS}

    def _refresh_locked(self) -> None:
        if self.process is None:
            return
        code = self.process.poll()
        if code is None:
            return
        self.last_exit_code = int(code)
        self.process = None
        self._reset_render_locked()
        self.last_transition_at = time.time()
        if self.desired_state == "running":
            self.last_error = f"FaceFusion exited unexpectedly with code {code}"

    def health(self) -> dict[str, Any]:
        # Docker probes liveness during CUDA startup and shutdown. Never block
        # behind a lifecycle operation or report a transitioning worker as idle.
        if not self.lock.acquire(blocking=False):
            return {"runtime": RUNTIME, "supervisor_version": SUPERVISOR_VERSION,
                    "status": "busy", "state": "transitioning"}
        try:
            return self.status()
        finally:
            self.lock.release()

    def status(self, *, authenticated: bool = False) -> dict[str, Any]:
        with self.lock:
            self._refresh_locked()
            running = self.process is not None
            remaining = max(0.0, self.lease_deadline_epoch - time.time()) if self.lease_deadline_epoch else 0.0
            return {
                **({"session": self.session, "render": self._render_locked()} if authenticated else {}),
                "status": "ok" if running or self.desired_state == "suspended" else "degraded",
                "runtime": RUNTIME,
                "version": VERSION,
                "supervisor_version": SUPERVISOR_VERSION,
                "upstream_commit": UPSTREAM_COMMIT,
                "state": "running" if running else "suspended",
                "desired_state": self.desired_state,
                "pid": self.process.pid if self.process is not None else None,
                "lease_remaining_seconds": round(remaining, 3),
                "last_exit_code": self.last_exit_code,
                "last_transition_at": self.last_transition_at,
                "last_error": self.last_error,
            }

    def _child_environment(self) -> dict[str, str]:
        environment = dict(os.environ)
        for key in tuple(environment):
            if "TOKEN" in key or "SECRET" in key or key == "B1_RUNTIME_CONTROL_TOKEN_FILE":
                environment.pop(key, None)
        environment.update(
            {
                "HOME": "/data/home",
                "XDG_CACHE_HOME": "/data/cache",
                # Caddy runs in a separate container on the dedicated
                # ``facefusion`` network.  Gradio therefore has to listen on
                # the container interface; the port is never published and
                # Caddy's authenticated route remains the only ingress path.
                "GRADIO_SERVER_NAME": "0.0.0.0",
                "GRADIO_SERVER_PORT": "7860",
                "GRADIO_ANALYTICS_ENABLED": "False",
            }
        )
        return environment

    def _drop_child_privileges(self) -> None:
        os.umask(0o077)
        os.setgroups([])
        os.setgid(self.child_gid)
        os.setuid(self.child_uid)

    def _wait_ready_locked(self, timeout_seconds: float) -> bool:
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            self._refresh_locked()
            if self.process is None:
                return False
            if self.lease_deadline_epoch is None or time.time() >= self.lease_deadline_epoch:
                self.last_error = "lease expired while FaceFusion was starting"
                return False
            if request_ready():
                return True
            time.sleep(0.5)
        return False

    def renew(self, session: str, deadline: float) -> dict[str, Any]:
        # A heartbeat must never spawn a child, take over a new session, or
        # treat a busy Gradio request queue as an unhealthy worker.
        with self.lock:
            self._refresh_locked()
            if (not session or session != self.session or self.process is None
                    or not self.lease_deadline_epoch or self.lease_deadline_epoch <= time.time()
                    or deadline <= time.time() or self._render_locked()["stalled"]):
                return {"status": "failed", "reason": "session_not_renewable"}
            self.lease_deadline_epoch = max(deadline, self.lease_deadline_epoch)
            return {"status": "ok", "runtime": RUNTIME, "action": "renew"}

    def resume(self, lease_deadline_epoch: float, timeout_seconds: float | None = None, *, session: str = "") -> dict[str, Any]:
        with self.lock:
            self._refresh_locked()
            if self.process is not None and session != self.session:
                return {"status": "failed", "reason": "session_mismatch"}
            self.lease_deadline_epoch = lease_deadline_epoch
            self.desired_state = "running"
            if self.process is not None:
                if request_ready(min(5.0, timeout_seconds or START_TIMEOUT_SECONDS)):
                    return {**self.status(), "action": "resume", "changed": False}
                self.last_error = "running FaceFusion process is not ready"
                return {**self.status(), "status": "failed", "action": "resume", "reason": "running_not_ready"}
            self.last_error = ""
            self.last_exit_code = None
            try:
                self._reset_render_locked()
                self.session = session
                self.progress_socket, sender = socket.socketpair(type=socket.SOCK_DGRAM)
                self.progress_socket.setblocking(False)
                with sender:
                    self.process = subprocess.Popen(
                        list(self.command),
                        cwd="/facefusion",
                        env={**self._child_environment(), "B1_RENDER_FD": str(sender.fileno())},
                        pass_fds=(sender.fileno(),),
                        start_new_session=True,
                        preexec_fn=self._drop_child_privileges,
                    )
            except OSError as exc:
                self._reset_render_locked()
                self.desired_state = "suspended"
                self.lease_deadline_epoch = None
                self.last_error = exc.__class__.__name__
                return {**self.status(), "status": "failed", "action": "resume", "reason": "process_start_failed"}
            self.last_transition_at = time.time()
            if self._wait_ready_locked(timeout_seconds or START_TIMEOUT_SECONDS):
                return {**self.status(), "action": "resume", "changed": True}
            self.last_error = "FaceFusion readiness timeout"
            self._terminate_locked(STOP_TIMEOUT_SECONDS)
            self.desired_state = "suspended"
            self.lease_deadline_epoch = None
            return {**self.status(), "status": "failed", "action": "resume", "reason": "readiness_timeout"}

    def _terminate_locked(self, timeout_seconds: float) -> bool:
        if self.process is None:
            return True
        process = self.process
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except PermissionError:
            self.last_error = "supervisor lacks permission to stop FaceFusion"
            return False
        try:
            process.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=10.0)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                pass
            except PermissionError:
                self.last_error = "supervisor lacks permission to kill FaceFusion"
                return False
        self.last_exit_code = process.returncode
        self.process = None
        self._reset_render_locked()
        self.last_transition_at = time.time()
        return True

    def suspend(self, timeout_seconds: float | None = None, *, reason: str = "scheduler_unload") -> dict[str, Any]:
        with self.lock:
            self._refresh_locked()
            changed = self.process is not None
            self.desired_state = "suspended"
            self.lease_deadline_epoch = None
            if not self._terminate_locked(timeout_seconds or STOP_TIMEOUT_SECONDS):
                return {**self.status(), "status": "failed", "action": "suspend", "reason": "process_exit_timeout"}
            self.last_error = ""
            return {**self.status(), "action": "suspend", "changed": changed, "reason": reason}

    def _monitor_lease(self) -> None:
        while not self.closed.wait(LEASE_POLL_SECONDS):
            with self.lock:
                self._refresh_locked()
                if self.process is not None and self._render_locked()["stalled"]:
                    print(json.dumps({"event": "facefusion_render_stalled", "seconds": STALL_SECONDS}), flush=True)
                    self.suspend(reason="render_stalled")
                if self.process is not None and self.lease_deadline_epoch is not None and time.time() >= self.lease_deadline_epoch:
                    print(json.dumps({"event": "facefusion_lease_expired", "active_jobs": self.render_count}), flush=True)
                    self.suspend(reason="lease_deadline_expired")

    def close(self) -> None:
        self.closed.set()
        self.suspend(reason="supervisor_shutdown")


class ControlServer(ThreadingHTTPServer):
    """Keep control and lease requests serviceable even at the cgroup PID limit."""

    def process_request(self, request, client_address):
        try:
            super().process_request(request, client_address)
        except RuntimeError as exc:
            if "can't start new thread" not in str(exc):
                raise
            # Last resort: use the existing accept thread. Never stream a video
            # on it, or let a partial request block it indefinitely.
            request.settimeout(2)
            print('{"event":"facefusion_control_thread_pressure"}', flush=True)
            self.process_request_thread(request, client_address)


class Handler(BaseHTTPRequestHandler):
    server_version = f"b1-facefusion-supervisor/{SUPERVISOR_VERSION}"
    supervisor: FaceFusionProcessSupervisor
    preview_slots = threading.BoundedSemaphore(3)
    stream_slots = threading.BoundedSemaphore(8)

    def media(self, path: str, payload: dict[str, Any] | None = None) -> None:
        if threading.current_thread() is threading.main_thread():
            return self.respond(503, {"detail": "Media service busy."})
        match = re.fullmatch(r"/b1/media/(list|play|download|thumbnail|metadata|rename|trash|restore|purge)(?:/([0-9a-f]{64}))?", path)
        if not match:
            return self.respond(404, {"detail": "Unknown media route."})
        action, key = match.groups()
        write = action in {"rename", "trash", "restore", "purge"}
        if write != (payload is not None) or (key is None) != (action == "list"):
            return self.respond(405, {"detail": "Unsupported media operation."})
        if write and (set(payload) != ({"name"} if action == "rename" else {"confirm"})
                      or (action != "rename" and payload["confirm"] != key)):
            return self.respond(400, {"detail": "Missing or invalid confirmation."})
        slots = self.preview_slots if action in ("thumbnail", "metadata") else self.stream_slots
        if not slots.acquire(timeout=8):
            return self.respond(503, {"detail": "Media service busy."})
        try:
            self.forward_media(action, key, payload, write)
        finally:
            slots.release()

    def forward_media(self, action, key, payload, write):
        from contextlib import nullcontext
        with self.supervisor.lock if write else nullcontext():
            state = self.supervisor.status(authenticated=True)
            req = {"action": action, "id": key, "name": (payload or {}).get("name"),
                   "head": self.command == "HEAD", "editor": bool(state["pid"]),
                   "busy": state["render"]["active"], "range": self.headers.get("Range"),
                   "if_range": self.headers.get("If-Range")}
            body = json.dumps(req).encode()
            if len(body) >= MAX_BODY_BYTES:
                return self.respond(400, {"detail": "Request too large."})
            proc = subprocess.Popen(
                ["/usr/bin/python3", "-IB", "/usr/local/libexec/b1_media.py"],
                user=self.supervisor.child_uid, group=self.supervisor.child_gid, extra_groups=[],
                cwd="/", env={"PATH": "/usr/bin:/bin", "HOME": "/tmp", "OPENBLAS_NUM_THREADS": "1"},
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
            try:
                proc.stdin.write(body)
                proc.stdin.close()
                status, headers = json.loads(proc.stdout.readline(8192))
                self.send_response(status)
                for name, value in headers.items():
                    if name in {"Content-Type", "Content-Length", "Content-Disposition", "Content-Range", "Accept-Ranges", "ETag"}:
                        self.send_header(name, str(value))
                self.send_header("Cache-Control", "private, no-store")
                self.end_headers()
                if self.command != "HEAD":
                    shutil.copyfileobj(proc.stdout, self.wfile, length=256*1024)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except ValueError:
                self.respond(503, {"detail": "Media service unavailable."})
            finally:
                proc.stdout.close()
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()

    def log_message(self, pattern: str, *args: Any) -> None:
        print(json.dumps({"event": "facefusion_supervisor_http", "message": pattern % args}, separators=(",", ":")), flush=True)

    def respond(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def require_auth(self) -> bool:
        if authorized(self.headers.get("Authorization")):
            return True
        self.respond(401, {"status": "unauthorized"})
        return False

    def read_payload(self) -> dict[str, Any] | None:
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        if size < 0 or size > MAX_BODY_BYTES:
            return None
        try:
            value = json.loads(self.rfile.read(size)) if size else {}
        except (OSError, ValueError):
            return None
        return value if isinstance(value, dict) else None

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/healthz":
            self.respond(200, self.supervisor.health())
            return
        if not self.require_auth():
            return
        if path == "/auth":
            self.respond(204, {})
        elif path == "/b1/runtime/status":
            self.respond(200, self.supervisor.status(authenticated=True))
        elif path.startswith("/b1/media/"):
            self.media(path)
        elif path == "/b1/runtime/metrics":
            self.respond(200, {"status": "ok", "runtime": RUNTIME, "gpu": gpu_metrics(), "memory": memory_metrics(), "facefusion": self.supervisor.status()})
        else:
            self.respond(404, {"status": "not_found"})

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    def do_POST(self) -> None:  # noqa: N802
        if not self.require_auth():
            return
        payload = self.read_payload()
        if payload is None:
            self.respond(400, {"status": "invalid", "reason": "invalid_json_or_body_too_large"})
            return
        if FORBIDDEN_PAYLOAD_FIELDS & set(payload):
            self.respond(400, {"status": "invalid", "reason": "command_fields_are_forbidden"})
            return
        if self.path.startswith("/b1/media/"):
            return self.media(self.path, payload)
        action = self.path.split("?", 1)[0].removeprefix("/b1/runtime/")
        if action in {"load", "warm", "smoke", "renew"}:
            try:
                deadline = parse_lease_deadline(payload.get("lease_expires_at"))
            except ValueError as exc:
                self.respond(400, {"status": "invalid", "runtime": RUNTIME, "action": action, "reason": str(exc)})
                return
            session = str(payload.get("job_id") or "")
            if action == "renew":
                result = self.supervisor.renew(session, deadline)
            else:
                result = self.supervisor.resume(deadline, session=session)
            result["action"] = action
        elif action in {"unload", "cancel", "recover"}:
            result = self.supervisor.suspend(reason=f"scheduler_{action}")
            result["action"] = action
        else:
            self.respond(404, {"status": "unsupported", "action": action})
            return
        self.respond(200 if result.get("status") == "ok" else 503, result)


def main() -> None:
    supervisor = FaceFusionProcessSupervisor()
    Handler.supervisor = supervisor
    server = ControlServer((CONTROL_LISTEN, CONTROL_PORT), Handler)

    def shutdown(_signum: int, _frame: Any) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    print(json.dumps({"event": "facefusion_supervisor_started", **supervisor.status()}, separators=(",", ":")), flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        supervisor.close()
        server.server_close()


if __name__ == "__main__":
    main()
