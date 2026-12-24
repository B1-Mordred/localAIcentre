"""Private B1 Bienenelfe bridge: the scheduler alone may start GPU work."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
import hmac
import json
import logging
import os
from pathlib import Path
import signal
import time

import anyio
import httpx
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from context_budget import context_budget, context_error

MANIFEST = json.loads(Path(__file__).with_name("bienenelfe.manifest.json").read_text())
MODEL = MANIFEST["id"]
REF = MODEL + "@" + MANIFEST["version"]
WINDOW = MANIFEST["resource_estimate"]["context_tokens"]
WEIGHTS = Path("/srv/b1-ai-hub/models") / MODEL / MANIFEST["version"]
MODEL_FILE = WEIGHTS / MANIFEST["files"][0]["path"]
ENGINE = Path("/llama/llama-server")
LOCAL = "http://127.0.0.1:8151"
LOG = logging.getLogger("uvicorn.error")
MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_REPLY_BYTES = 8 * 1024 * 1024
ALLOWED = frozenset({
    "messages", "stream", "stream_options", "max_tokens", "max_completion_tokens", "n_predict",
    "temperature", "top_p", "top_k", "min_p", "seed", "stop", "frequency_penalty",
    "presence_penalty", "repeat_penalty", "response_format", "tools", "tool_choice",
    "parallel_tool_calls",
})


def prepared() -> bool:
    # The catalog verified the full blob. Health checks must not read 21GB every time.
    try:
        return (WINDOW == 32768 and os.access(ENGINE, os.X_OK)
                and MODEL_FILE.is_file() and not MODEL_FILE.is_symlink()
                and MODEL_FILE.stat().st_size == MANIFEST["files"][0]["size_bytes"]
                and (WEIGHTS / "manifest.b1.json").is_file()
                and all((Path("/runtime") / f).is_file()
                        for f in ("libcublas.so.12", "libcublasLt.so.12", "libcudart.so.12")))
    except OSError:
        return False


async def body(request: Request) -> dict:
    key = request.app.state.token
    if not key or not hmac.compare_digest(request.headers.get("authorization", "").encode(), b"Bearer " + key):
        raise HTTPException(401, "invalid runtime token")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_BODY_BYTES:
            raise HTTPException(413, "request too large")
        raw.extend(chunk)
    try:
        value = json.loads(raw or b"{}")
    except (ValueError, RecursionError):
        raise HTTPException(400, "expected a JSON object")
    if not isinstance(value, dict):
        raise HTTPException(400, "expected a JSON object")
    return value


def generation_payload(data: dict) -> dict:
    if data.get("model") not in (MODEL, *MANIFEST["aliases"]) or data.get("b1_resolved_model_version", REF) != REF:
        raise HTTPException(404, "model is not installed here")
    if not isinstance(data.get("messages"), list) or not data["messages"]:
        raise HTTPException(400, "messages are required")
    # No backend URL, files, grammar programs, log options, adapters, slots or cache controls.
    out = {k: v for k, v in data.items() if k in ALLOWED and v is not None}
    messages = []
    for msg in out["messages"]:
        if not isinstance(msg, dict) or msg.get("role") not in {"user", "system", "assistant", "tool", "developer"}:
            raise HTTPException(400, "invalid message")
        content = msg.get("content")
        if isinstance(content, list):
            if any(not isinstance(p, dict) or p.get("type") not in ("text", "input_text")
                   or not isinstance(p.get("text"), str) for p in content):
                raise HTTPException(422, "Bienenelfe accepts text only")
            msg = {**msg, "content": "\n".join(p["text"] for p in content)}
        elif content is not None and not isinstance(content, str):
            raise HTTPException(400, "invalid message content")
        messages.append(msg)
    out.update(model=MODEL, messages=messages, cache_prompt=False)
    try:
        cap = context_budget(WINDOW, 0, out)["generation_reserve_tokens"]
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    kwargs = data.get("chat_template_kwargs", {})
    if not isinstance(kwargs, dict):
        raise HTTPException(422, "invalid chat template options")
    enable = kwargs.get("enable_thinking", data.get("enable_thinking"))
    if enable is not None and type(enable) is not bool:
        raise HTTPException(422, "enable_thinking must be boolean")
    effort = kwargs.get("reasoning_effort", data.get("reasoning_effort"))
    if enable is False:
        effort = "none"
    if effort is None:
        effort = "low" if cap >= 512 or enable else "none"
    if effort not in ("none", "minimal", "low", "medium", "high", "max"):
        raise HTTPException(422, "unsupported reasoning effort")
    effort = {"minimal": "low", "max": "high"}.get(effort, effort)
    out.update(reasoning_effort=effort, chat_template_kwargs={
        "enable_thinking": effort != "none", "reasoning_effort": effort,
    })
    return out


def command():
    # Match the validated 896 MiB expert cache, full 32K F16 KV and one sequence.
    return [
        str(ENGINE), "--model", str(MODEL_FILE), "--alias", MODEL, "--host", "127.0.0.1",
        "--port", "8151", "--offline", "--no-webui", "--no-mmproj", "--ctx-size", str(WINDOW),
        "--parallel", "1", "--no-context-shift", "--no-cache-prompt", "--cache-ram", "0",
        "--ctx-checkpoints", "0", "--threads-http", "2", "--threads", "5", "--threads-batch", "6",
        "--batch-size", "2048", "--ubatch-size", "2048", "--flash-attn", "on",
        "--cache-type-k", "f16", "--cache-type-v", "f16", "--fit", "off", "--gpu-layers", "all",
        "--n-cpu-moe", "50", "--jinja", "--reasoning", "on", "--reasoning-format", "deepseek",
        "--load-mode", "mmap", "--no-repack", "--moe-cache-mib", "896", "--moe-cache-cpu-share", "0",
        "--log-colors", "off", "--log-verbosity", "2", "--temp", "0", "--top-k", "128",
        "--top-p", "0.99", "--min-p", "0",
    ]


class Engine:
    def __init__(self):
        self.guard = asyncio.Lock()
        self.process: asyncio.subprocess.Process | None = None
        self.client = httpx.AsyncClient(base_url=LOCAL, timeout=httpx.Timeout(900, connect=3), trust_env=False)
        self.ready = False
        self.active = False
        self.loaded_at = 0.0
        self.load_ms = 0
        self.last_used = time.monotonic()

    def alive(self):
        return self.process is not None and self.process.returncode is None

    def status(self):
        return {"status": "ok", "runtime": "bienenelfe", "model": MODEL, "context_tokens": WINDOW,
                "work": {"loaded": self.ready and self.alive(), "active_requests": int(self.active),
                         "queued_requests": 0}, "load_ms": self.load_ms}

    async def healthy(self):
        if not self.alive():
            return False
        try:
            r = await self.client.get("/health", timeout=2.0)
            if r.status_code != 200:
                return False
            props = (await self.client.get("/props", timeout=3.0)).raise_for_status().json()
            return (props["default_generation_settings"]["n_ctx"] == WINDOW and props["total_slots"] == 1
                    and props["model_alias"] == MODEL and "thinking_disabled" in props["chat_template"])
        except (httpx.HTTPError, AttributeError, KeyError, TypeError, ValueError):
            return False

    async def stop(self):
        proc = self.process
        self.ready = False
        if proc is None:
            return
        with suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGTERM)
        try:
            await asyncio.wait_for(proc.wait(), 9)
        except asyncio.TimeoutError:
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            await asyncio.wait_for(proc.wait(), 4)
        self.process = None
        LOG.info("Bienenelfe process stopped (rc=%s)", proc.returncode)

    async def start(self):
        if self.ready and await self.healthy():
            self.last_used = time.monotonic()
            return
        await self.stop()
        if not prepared():
            raise HTTPException(503, "Bienenelfe files not ready")
        started = time.monotonic()
        self.process = await asyncio.create_subprocess_exec(
            *command(), cwd="/tmp", start_new_session=True,
            # No native request/response data in logs.
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            stdin=asyncio.subprocess.DEVNULL,
        )
        try:
            while time.monotonic() - started < 240 and self.alive():
                if await self.healthy():
                    self.load_ms = round(1000 * (time.monotonic() - started))
                    self.ready = True
                    self.loaded_at = self.last_used = time.monotonic()
                    LOG.info("Bienenelfe ready (load_ms=%d)", self.load_ms)
                    return
                await asyncio.sleep(.25)
            raise HTTPException(503, "Bienenelfe failed readiness check")
        finally:
            if not self.ready:
                with anyio.CancelScope(shield=True):
                    await self.stop()

    async def budget(self, payload):
        if not (self.ready and self.alive()):
            raise HTTPException(503, "not loaded by scheduler")
        try:
            r = await self.client.post("/apply-template", json=payload, timeout=60)
            if r.status_code in (400, 422):
                raise HTTPException(400, "invalid chat template input")
            prompt = r.raise_for_status().json()["prompt"]
            if not isinstance(prompt, str):
                raise TypeError("no prompt")
            r = await self.client.post("/tokenize", json={
                "content": prompt, "add_special": True, "parse_special": True,
            }, timeout=60)
            tokens = r.raise_for_status().json()["tokens"]
            if not isinstance(tokens, list) or not tokens:
                raise TypeError("missing token count")
            return context_budget(WINDOW, len(tokens), payload)
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            raise HTTPException(503, "exact context measurement unavailable")

    async def close(self):
        await self.stop()
        await self.client.aclose()


@asynccontextmanager
async def lifespan(app):
    token = Path("/run/secrets/runtime_token").read_bytes().strip()
    if len(token) < 32:
        raise RuntimeError("Bienenelfe token missing or too short")
    app.state.token = token
    engine = app.state.engine = Engine()
    try:
        yield
    finally:
        await engine.close()


async def ready(request):
    ok = prepared()
    return JSONResponse({"status": "ok" if ok else "unavailable", "runtime": "bienenelfe",
                         "loaded": request.app.state.engine.status()["work"]["loaded"]},
                        status_code=200 if ok else 503)


async def controls(request):
    data = await body(request)
    engine = request.app.state.engine
    action = request.path_params["action"]
    if action == "status" and request.method == "GET":
        return JSONResponse(engine.status())
    if request.method != "POST" or action not in {"load", "warm", "unload", "cancel", "recover", "smoke", "context"}:
        raise HTTPException(404)
    if action in ("cancel", "recover"):
        # Interrupt an active stream even if its generator is blocked on an engine read.
        async with engine.guard:
            await engine.stop()
    else:
        if engine.guard.locked() or engine.active:
            raise HTTPException(409, "runtime busy")
        async with engine.guard:
            if action == "context":
                return JSONResponse(await engine.budget(generation_payload(data)))
            if action == "unload":
                await engine.stop()
            else:
                if data.get("model") != MODEL or data.get("resolved_model_version") != REF:
                    raise HTTPException(404, "unrecognized model revision")
                await engine.start()
                if action == "smoke":
                    r = await engine.client.post("/v1/chat/completions", json=generation_payload({
                        "model": MODEL, "messages": [{"role": "user", "content": "Reply with OK."}],
                        "temperature": 0, "max_tokens": 12,
                    }), timeout=180)
                    if r.status_code != 200 or not r.json()["choices"][0]["message"].get("content"):
                        raise HTTPException(502, "Bienenelfe smoke response missing")
    return JSONResponse({**engine.status(), "action": action, "engine": "llama.cpp-cuda",
                         "placeholder": False, "strategy": "managed-process", "resolved_model_version": REF})


class Relay(StreamingResponse):
    """StreamingResponse cleanup must also run if the client drops before its first byte."""
    def __init__(self, response, engine):
        self.upstream = response
        self.engine = engine
        self.complete = False
        super().__init__(self.forward(), media_type="text/event-stream",
                         headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    async def forward(self):
        async for part in self.upstream.aiter_bytes():
            yield part
        self.complete = True

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await finish(self.engine, self.upstream, self.complete)

async def finish(engine, response, complete):
    async with engine.guard:
        try:
            if response is not None:
                await response.aclose()
        finally:
            try:
                if not complete:
                    await engine.stop()
            finally:
                engine.active = False
                engine.last_used = time.monotonic()


async def chat(request):
    data = generation_payload(await body(request))
    engine = request.app.state.engine
    if engine.guard.locked() or engine.active:
        raise HTTPException(409, "runtime busy")
    async with engine.guard:
        budget = await engine.budget(data)
        if not budget["fits"]:
            return JSONResponse(context_error(budget), status_code=400)
        data["max_tokens"] = budget["generation_reserve_tokens"]
        data.pop("max_completion_tokens", None)
        data.pop("n_predict", None)
        engine.active = True
    upstream = None
    relay = complete = False
    try:
        req = engine.client.build_request("POST", "/v1/chat/completions", json=data)
        upstream = await engine.client.send(req, stream=True)
        if upstream.status_code == 200 and data.get("stream") is True:
            if "text/event-stream" not in upstream.headers.get("content-type", ""):
                raise HTTPException(502, "expected event stream")
            result = Relay(upstream, engine)
            relay = True
            return result
        raw = bytearray()
        async for part in upstream.aiter_bytes():
            if len(raw) + len(part) > MAX_REPLY_BYTES:
                raise HTTPException(502, "unexpected response size")
            raw.extend(part)
        complete = upstream.status_code < 500
        if not complete:
            raise HTTPException(502, "Bienenelfe engine failed")
        if upstream.status_code >= 400:
            raise HTTPException(upstream.status_code, "invalid Bienenelfe chat request")
        return Response(bytes(raw), status_code=upstream.status_code, media_type="application/json")
    except httpx.HTTPError:
        raise HTTPException(502, "Bienenelfe connection closed")
    finally:
        if not relay:
            with anyio.CancelScope(shield=True):
                await finish(engine, upstream, complete)


async def failure(request, exc):
    return JSONResponse({"status": "failed", "error": {"message": str(exc.detail)},
                         "reason": str(exc.detail)}, status_code=exc.status_code)


app = Starlette(lifespan=lifespan, routes=[
    Route("/readyz", ready, methods=["GET"]),
    Route("/b1/runtime/{action}", controls, methods=["GET", "POST"]),
    Route("/v1/chat/completions", chat, methods=["POST"]),
], exception_handlers={HTTPException: failure})
