"""Narrow, authenticated private Lan P40 worker. One disposable WanGP child per lease."""
import base64
from dataclasses import dataclass, field
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess as sp
import sys
import tempfile
import threading
import time
from PIL import Image, ImageOps

import render

RUNTIME = "lan-p40-wangp"
TIMEOUT = 1800
HEARTBEAT = 35
RETENTION = 150
BODY_LIMIT = 12 * 1024**2
CLIPS = {("384x256", 17), ("640x352", 33)}
GPU_CMD = ["nvidia-smi", "--query-gpu=index,name,uuid,memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu,power.draw,power.limit", "--format=csv,noheader,nounits"]
CG = Path("/sys/fs/cgroup")


def snapshot():
    line = sp.check_output(GPU_CMD, timeout=4, text=True).strip()
    if "\n" in line:
        raise RuntimeError("gpu_count")
    index, name, uid, total, used, free, util, temp, draw, limit = (s.strip() for s in line.split(","))
    memory = {line.split(":")[0]: int(line.split()[1]) for line in Path("/proc/meminfo").read_text().splitlines()
              if line.startswith(("MemTotal:", "MemAvailable:"))}
    avail = memory["MemAvailable"]
    events = dict(l.split() for l in (CG / "memory.events").read_text().splitlines())
    return dict(index=int(index), name=name, uuid=uid, memory_total_mib=int(total),
                memory_used_mib=int(used), memory_free_mib=int(free), utilization_gpu_percent=int(util),
                temperature_c=int(temp), power_draw_w=float(draw), power_limit_w=float(limit),
                host_available_mib=avail // 1024, host_used_bytes=(memory["MemTotal"] - avail) * 1024,
                swap=int((CG / "memory.swap.current").read_text()),
                swap_max=int((CG / "memory.swap.max").read_text()), oom=int(events["oom"]),
                oom_kill=int(events["oom_kill"]), container_bytes=int((CG / "memory.current").read_text()))


def gate(info, baseline=None):
    if (info["name"] != "Tesla P40" or info["power_limit_w"] != 125
            or info["temperature_c"] >= 88 or not math.isfinite(info["power_draw_w"])):
        return "power_or_thermal_guard"
    if info["memory_free_mib"] < 1024 or info["host_available_mib"] < 8192:
        return "memory_reserve"
    if info["swap_max"] or info["swap"]:
        return "swap_guard"
    if baseline:
        if any(info[k] != baseline[k] for k in ("uuid", "oom", "oom_kill")):
            return "memory_or_device_changed"
    elif info["temperature_c"] > 45 or info["memory_free_mib"] < 22100 or info["host_available_mib"] < 80 * 1024:
        return "start_guard"
    return None


def prompt_ok(value):
    return (isinstance(value, str) and 1 <= len(value) <= 1500 and value.strip()
            and value.isprintable() and value.strip()[0].isalnum()
            and not set("{}[]<>|\\/@#$!;") & set(value))


def prepare(data, folder):
    mode = data.get("mode")
    fields = {"mode", "prompt", "resolution", "frames", "seed"}
    if mode == "i2v":
        fields.add("image")
    if not isinstance(mode, str) or mode not in render.MODES or set(data) != fields:
        raise ValueError("unexpected_fields")
    if (not prompt_ok(data["prompt"]) or type(data["seed"]) is not int or not 0 <= data["seed"] < 2**31
            or type(data["frames"]) is not int or not isinstance(data["resolution"], str)
            or (data["resolution"], data["frames"]) not in CLIPS
            or (mode == "i2v" and not isinstance(data["image"], str))):
        raise ValueError("bad_parameters")
    if mode == "t2v":
        (folder / "request.json").write_text(json.dumps(data))
        return
    raw = base64.b64decode(data.pop("image"), validate=True)
    if len(raw) > 8 * 1024**2:
        raise ValueError("too_large")
    with Image.open(io.BytesIO(raw), formats=["PNG"]) as source:
        if min(source.size) < 32 or max(source.size) > 4096 or source.n_frames != 1:
            raise ValueError("bad_dimensions")
        rgb = ImageOps.exif_transpose(source).convert("RGB")
        rgb.info.clear()
        rgb.save(folder / "input.png")
    (folder / "request.json").write_text(json.dumps(data))


def check_clip(folder, spec):
    clip = folder / "output.mp4"
    if not clip.is_file() or clip.is_symlink() or not 1024 < clip.stat().st_size <= 32 << 20:
        raise RuntimeError("artifact_size")
    probe = sp.check_output(["ffprobe", "-v", "error", "-count_frames",
                             "-show_entries", "stream=codec_name,width,height,nb_read_frames,r_frame_rate",
                             "-of", "json", str(clip)], timeout=25, text=True)
    stream, = json.loads(probe)["streams"]
    if (stream["codec_name"] != "h264" or f'{stream["width"]}x{stream["height"]}' != spec["resolution"]
            or int(stream["nb_read_frames"]) != spec["frames"] or stream["r_frame_rate"] != "16/1"):
        raise RuntimeError("artifact_format")
    return hashlib.sha256(clip.read_bytes()).hexdigest()


@dataclass
class Task:
    job_id: str
    epoch: int
    directory: Path
    before: dict
    start: float = field(default_factory=time.monotonic)
    ping: float = field(default_factory=time.monotonic)
    cancel: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)
    status: str = "running"
    error: str = ""
    digest: str = ""
    stats: dict = field(default_factory=dict)


    def sample(self):
        info = snapshot()
        self.stats = dict(self.stats,
            seconds=round(time.monotonic() - self.start, 2),
            peak_c=max(self.stats.get("peak_c", 0), info["temperature_c"]),
            min_free_mib=min(self.stats.get("min_free_mib", 1 << 30), info["memory_free_mib"]),
            min_ram_mib=min(self.stats.get("min_ram_mib", 1 << 30), info["host_available_mib"]),
            peak_bytes=max(self.stats.get("peak_bytes", 0), info["container_bytes"]),
            peak_host_bytes=max(self.stats.get("peak_host_bytes", 0), info["host_used_bytes"]),
            peak_vram_mib=max(self.stats.get("peak_vram_mib", 0), info["memory_used_mib"]),
            cap=info["power_limit_w"], peak_watts=max(self.stats.get("peak_watts", 0), info["power_draw_w"]),
            swap=info["swap"], oom_kill=info["oom_kill"] - self.before["oom_kill"])
        error = gate(info, self.before)
        if error:
            raise RuntimeError(error)
        return info

    def state(self):
        state = dict(status=self.status, metrics=self.stats, reason=self.error, sha256=self.digest,
                     preview=(self.directory / "preview.jpg").exists())
        try:
            progress = json.loads((self.directory / "progress.json").read_text())
            state.update({k: int(progress[k]) for k in ("step", "steps", "progress")})
            if progress["phase"] in {"loading_model", "encoding_text", "inference", "decoding", "saving"}:
                state["phase"] = progress["phase"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return state


    def run(self, spec):
        proc = None
        success = False
        try:
            self.sample()
            # Never share input, prompt history, caches or scratch between jobs.
            env = dict(os.environ, HOME=str(self.directory), TMPDIR=str(self.directory),
                       HF_HOME=str(self.directory / "hf"), GRADIO_TEMP_DIR=str(self.directory / "gradio"),
                       XDG_CACHE_HOME=str(self.directory / "cache"))
            proc = sp.Popen([sys.executable, "-B", "/opt/b1/render.py", str(self.directory)], env=env,
                            stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.DEVNULL, start_new_session=True)
            while proc.poll() is None:
                if self.cancel.is_set():
                    raise RuntimeError("cancelled")
                if time.monotonic() - self.ping > HEARTBEAT:
                    raise RuntimeError("lost_owner")
                if time.monotonic() - self.start > TIMEOUT:
                    raise RuntimeError("deadline")
                self.sample()
                self.cancel.wait(0.75)
            if proc.returncode:
                raise RuntimeError("render_failed")
            if self.cancel.is_set() or time.monotonic() - self.ping > HEARTBEAT:
                raise RuntimeError("owner_or_task_ended")
            self.digest = check_clip(self.directory, spec)
            evidence = json.loads((self.directory / "evidence.json").read_text())
            self.stats.update(fp32_video_sdpa=int(evidence["fp32_video_sdpa"]), solver=evidence["solver"],
                              timesteps=evidence["timesteps"], estimates=evidence["estimates"])
            success = True
        except RuntimeError as err:
            self.error = str(err)[:64]
        except Exception:
            self.error = "worker_error"
        finally:
            if proc is not None:
                if proc.poll() is None and self.cancel.is_set():
                    try:
                        proc.terminate()
                        proc.wait(timeout=4)
                    except (ProcessLookupError, sp.TimeoutExpired):
                        pass
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()
            try:
                for _ in range(10):
                    last = self.sample()
                    if last["memory_free_mib"] >= self.before["memory_free_mib"] - 128:
                        self.stats["released_mib"] = last["memory_free_mib"]
                        break
                    time.sleep(.4)
                else:
                    self.error = "release_unverified"
            except Exception:
                self.error = self.error or "postcheck_failed"
            self.status = "completed" if success and not self.error else "failed"
            if self.cancel.is_set() and self.error in ("", "cancelled", "owner_or_task_ended"):
                self.status = "cancelled" if "released_mib" in self.stats else "failed"
            self.done.set()


class Queue:
    def __init__(self):
        self.lock = threading.Lock()
        self.current = None
        self.last_epoch = 0

    def forget(self):
        if self.current and self.current.done.is_set():
            shutil.rmtree(self.current.directory)
            self.current = None

    def expire(self):
        with self.lock:
            if self.current and time.monotonic() - self.current.ping > RETENTION:
                self.forget()

    def control(self, action, data):
        with self.lock:
            task = self.current
            busy = bool(task and not task.done.is_set())
            if action in ("unload", "recover", "cancel"):
                if task and action == "cancel" and (
                        data.get("job_id") != task.job_id or type(data.get("epoch")) is not int
                        or data["epoch"] != task.epoch):
                    return 409, {"status": "stale"}
                if busy:
                    if action != "cancel":
                        return 409, {"status": "busy"}
                    task.cancel.set()
                    if not task.done.wait(timeout=15):
                        return 503, {"status": "failed", "reason": "cancel_incomplete"}
                if task and "released_mib" not in task.stats:
                    return 503, {"status": "failed", "reason": "release_unverified"}
                self.forget()
            elif action in ("load", "warm", "smoke"):
                if busy:
                    return 409, {"status": "busy"}
                render.verify()
                reason = gate(snapshot())
                if reason:
                    return 503, {"status": "failed", "reason": reason}
            else:
                return 404, {"status": "unsupported"}
            return 200, dict(status="ok", runtime=RUNTIME, action=action, loaded=False)


    def job(self, action, data):
        job_id = data.get("job_id")
        epoch = data.get("epoch")
        if (not isinstance(job_id, str) or not re.fullmatch("job_[0-9a-f]{32}", job_id)
                or type(epoch) is not int or epoch < 1):
            return 422, {"reason": "job_fence"}
        with self.lock:
            task = self.current
            if action == "start":
                if self.last_epoch >= epoch or task and not task.done.is_set():
                    return 409, {"reason": "busy_or_stale"}
                if set(data) != {"job_id","epoch","settings"} or not isinstance(data["settings"], dict):
                    return 422, {"reason": "settings"}
                render.verify()
                before = snapshot()
                reason = gate(before)
                if reason:
                    return 503, {"reason": reason}
                self.forget()
                folder = Path(tempfile.mkdtemp(prefix="b1-video-"))
                try:
                    spec = data["settings"].copy()
                    prepare(spec, folder)
                except (KeyError, OSError, SyntaxError, ValueError, Image.DecompressionBombError):
                    shutil.rmtree(folder)
                    return 422, {"reason": "invalid_input"}
                except Exception:
                    shutil.rmtree(folder)
                    raise
                self.last_epoch = epoch
                self.current = Task(job_id, epoch, folder, before)
                try:
                    threading.Thread(target=self.current.run, args=(spec,), daemon=False).start()
                except Exception:
                    self.current = None
                    shutil.rmtree(folder)
                    raise
                return 202, {"status": "running"}
            if not task or (job_id, epoch) != (task.job_id, task.epoch):
                return 404, {"reason": "unknown_job"}
            if action == "heartbeat":
                task.ping = time.monotonic()
                return 200, task.state()
            if action == "fetch" and task.status == "completed":
                return 200, (task.directory / "output.mp4").read_bytes()
            if action == "preview" and (task.directory / "preview.jpg").exists():
                return 200, (task.directory / "preview.jpg").read_bytes()
            if action == "close":
                task.cancel.set()
                if not task.done.wait(timeout=15):
                    return 503, {"reason": "stop_failed"}
                status = task.state()
                self.forget()
                if "released_mib" not in status["metrics"]:
                    return 503, status
                return 200, status
            return 404, {"reason": "not_ready"}


queue = Queue()
TOKEN = Path("/run/secrets/runtime_control_token")


class API(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def dispatch(self):
        auth = self.headers.get("Authorization", "").encode()
        key = TOKEN.read_bytes().strip()
        if not key or not hmac.compare_digest(auth, b"Bearer " + key):
            return 401, {"status": "unauthorized"}
        if self.command == "GET":
            if self.path in {"/healthz", "/b1/runtime/status"}:
                task = queue.current
                return 200, dict(status="ok", runtime=RUNTIME, engine="WanGP",
                                 loaded=bool(task and not task.done.is_set()))
            if self.path == "/b1/runtime/metrics":
                info = snapshot()
                return 200, dict(status="ok", runtime=RUNTIME, gpu=dict(available=True, devices=[info]),
                                 memory=dict(available=True, used_bytes=info["host_used_bytes"]))
        if self.command == "POST":
            n = int(self.headers.get("Content-Length", 0))
            if not 0 < n <= BODY_LIMIT or self.headers.get_content_type() != "application/json":
                return 413, {"reason": "invalid_body"}
            body = json.loads(self.rfile.read(n))
            if not isinstance(body, dict):
                return 400, {"reason": "invalid_body"}
            if self.path.startswith("/b1/runtime/"):
                return queue.control(self.path[12:], body)
            if self.path.startswith("/b1/jobs/"):
                return queue.job(self.path[9:], body)
        return 404, {"status": "not_found"}

    def do_GET(self):
        try:
            code, data = self.dispatch()
        except (ValueError, RecursionError, UnicodeError):
            code, data = 400, {"status": "invalid"}
        except Exception:
            code, data = 503, {"status": "failed", "reason": "worker_unavailable"}
        if isinstance(data, bytes):
            mime = "image/jpeg" if self.path.endswith("/preview") else "video/mp4"
        else:
            mime = "application/json"
            data = json.dumps(data, allow_nan=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    do_POST = do_GET


def serve():
    render.verify()
    stopping = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stopping.set())
    with ThreadingHTTPServer(("0.0.0.0", 8090), API) as server:
        server.timeout = 1
        while not stopping.is_set():
            server.handle_request()
            queue.expire()
        with queue.lock:
            if queue.current:
                queue.current.cancel.set()
                queue.current.done.wait(timeout=20)
                queue.forget()


if __name__ == "__main__":
    if sys.argv[1:] == ["health"]:
        from urllib.request import Request, urlopen
        request = Request("http://127.0.0.1:8090/healthz",
                          headers={"Authorization": "Bearer " + TOKEN.read_text().strip()})
        with urlopen(request, timeout=5) as response:
            sys.exit(json.load(response).get("runtime") != RUNTIME)
    else:
        serve()
