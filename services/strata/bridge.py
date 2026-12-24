"""Private B1 Strata bridge: the scheduler alone may start GPU work."""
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

MANIFEST = json.loads(Path(__file__).with_name("compact.manifest.json").read_text())
MODEL = MANIFEST["id"]
REF = MODEL + "@" + MANIFEST["version"]
WINDOW = MANIFEST["resource_estimate"]["context_tokens"]
WEIGHTS = Path("/srv/b1-ai-hub/models") / MODEL / MANIFEST["version"]
PROFILE = Path("/prepared/compact.json")
ENGINE = Path("/opt/strata/engine/strata")
CLI = Path("/opt/strata/control/bin/strata")
LOCAL = "http://127.0.0.1:8765"
LOG = logging.getLogger("uvicorn.error")
MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_REPLY_BYTES = 8 * 1024 * 1024


def matches_profile(cfg: dict) -> bool:
    """Fail readiness before loading a stale context or the streaming KV profile."""
    args = cfg.get("args")
    env = cfg.get("env")
    if not isinstance(args, list) or not isinstance(env, dict):
        return False
    required = {"--max-context": str(WINDOW), "--kv": "int8", "--prefill": "512",
                "--vram-reserve-mib": "1920", "--ram-keep-gib": "6"}
    return (all(args.count(key) == 1 and args[args.index(key)+1:args.index(key)+2] == [value]
                for key, value in required.items())
            and not any(opt in args for opt in ("--kv-grow", "--kv-resident", "--mtp", "--max-ctx"))
            and cfg.get("qwen4_mtp_mode") == "off"
            and env.get("STRATA_KV_AUTO_RESIDENT") == "0"
            and env.get("STRATA_PREFILL_LM_MARGIN_MIB") == "1088")


def prepared() -> bool:
    try:
        base = PROFILE.parent / "main/compact"
        converted = ("Compact.gguf", "profile.bin", "pack/native_experts.txt", "pack/tokenizer/vocab.json",
                     "mtp/rt/dense.bin", "mtp/rt/dense.txt", "mtp/rt/experts.txt")
        cfg = json.loads(PROFILE.read_text())
        return (isinstance(cfg, dict) and cfg.get("model_name") == MODEL and cfg.get("exe") == str(ENGINE)
                and cfg.get("host") == "127.0.0.1" and cfg.get("port") == 8765 and matches_profile(cfg)
                and os.access(CLI, os.X_OK) and os.access(ENGINE, os.X_OK)
                and all((base / name).is_file() and (base / name).stat().st_size > 0 for name in converted)
                and all((WEIGHTS / f["path"]).is_file() and not (WEIGHTS / f["path"]).is_symlink()
                        and (WEIGHTS / f["path"]).stat().st_size == f["size_bytes"] for f in MANIFEST["files"]))
    except (OSError, ValueError):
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
    # No server settings, MCP, URLs, local images, code execution or arbitrary Strata options.
    allowed = {
        "messages", "stream", "stream_options", "max_tokens", "max_completion_tokens",
        "temperature", "top_p", "top_k", "min_p", "seed", "stop", "frequency_penalty",
        "presence_penalty", "repetition_penalty", "response_format", "tools",
        "tool_choice", "parallel_tool_calls", "reasoning_effort", "enable_thinking",
    }
    out = {k: v for k, v in data.items() if k in allowed and v is not None}
    for message in out["messages"]:
        if not isinstance(message, dict):
            raise HTTPException(400, "invalid message")
        content = message.get("content")
        if isinstance(content, list):
            if any(not isinstance(p, dict) or p.get("type") not in ("text", "input_text")
                   or not isinstance(p.get("text"), str) for p in content):
                raise HTTPException(422, "Compact is configured for text only")
        elif content is not None and not isinstance(content, str):
            raise HTTPException(400, "invalid message content")
    out["model"] = MODEL
    return out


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
        return {"status": "ok", "runtime": "strata", "model": MODEL, "context_tokens": WINDOW,
                "work": {"loaded": self.ready and self.alive(), "active_requests": int(self.active),
                         "queued_requests": 0}, "load_ms": self.load_ms}

    async def healthy(self):
        if not self.alive():
            return False
        try:
            r = await self.client.get("/health", timeout=2.0)
            h = r.json()
            return (r.status_code == 200 and h.get("loaded") is True
                    and h.get("service") == "strata" and int(h["max_context"]) == WINDOW)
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
        LOG.info("Strata process stopped (rc=%s)", proc.returncode)

    async def start(self):
        if self.ready and await self.healthy():
            self.last_used = time.monotonic()
            return
        await self.stop()
        if not prepared():
            raise HTTPException(503, "Compact files not ready")
        started = time.monotonic()
        command = [str(CLI), "serve", "--profile", str(PROFILE), "--engine", "strata",
                   "--host", "127.0.0.1", "--port", "8765", "--parallel", "1",
                   "--max-queue", "0", "--offline", "--shutdown-timeout", "3"]
        with open("/tmp/strata-startup.log", "wb") as out:
            self.process = await asyncio.create_subprocess_exec(
                *command, cwd=CLI.parent.parent, start_new_session=True,
                stdout=out, stderr=asyncio.subprocess.STDOUT, stdin=asyncio.subprocess.DEVNULL,
            )
        try:
            while time.monotonic() - started < 240 and self.alive():
                if await self.healthy():
                    self.load_ms = round(1000 * (time.monotonic() - started))
                    self.ready = True
                    self.loaded_at = self.last_used = time.monotonic()
                    LOG.info("Compact ready (load_ms=%d)", self.load_ms)
                    return
                await asyncio.sleep(.25)
            raise HTTPException(503, "Compact failed readiness check")
        finally:
            if not self.ready:
                with anyio.CancelScope(shield=True):
                    await self.stop()

    async def budget(self, payload):
        if not (self.ready and self.alive()):
            raise HTTPException(503, "not loaded by scheduler")
        try:
            r = await self.client.post("/v1/tokenize", json=payload, timeout=60)
            if r.status_code == 400:
                raise HTTPException(400, "invalid chat input")
            r.raise_for_status()
            counts = r.json()
            if counts["max_model_len"] != WINDOW:
                raise HTTPException(503, "engine context mismatch")
            return context_budget(WINDOW, counts["count"], payload)
        except (httpx.HTTPError, KeyError, TypeError):
            raise HTTPException(503, "tokenizer unavailable")
        except ValueError:
            raise HTTPException(400, "invalid chat token limit")

    async def close(self):
        await self.stop()
        await self.client.aclose()


@asynccontextmanager
async def lifespan(app):
    token = Path("/run/secrets/strata_token").read_bytes().strip()
    if len(token) < 32:
        raise RuntimeError("Strata token missing or too short")
    app.state.token = token
    engine = app.state.engine = Engine()
    try:
        yield
    finally:
        await engine.close()


async def ready(request):
    ok = prepared()
    return JSONResponse({"status": "ok" if ok else "unavailable", "runtime": "strata",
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
                    r = await engine.client.post("/v1/chat/completions", json={
                        "model": MODEL, "messages": [{"role": "user", "content": "Reply with OK."}],
                        "temperature": 0, "max_tokens": 12,
                    }, timeout=180)
                    if r.status_code != 200 or not r.json()["choices"][0]["message"].get("content"):
                        raise HTTPException(502, "Compact smoke response missing")
    return JSONResponse({**engine.status(), "action": action, "engine": "strata-q4-lite",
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
            raise HTTPException(502, "Strata engine failed")
        if upstream.status_code >= 400:
            raise HTTPException(upstream.status_code, "invalid Strata chat request")
        return Response(bytes(raw), status_code=upstream.status_code, media_type="application/json")
    except httpx.HTTPError:
        raise HTTPException(502, "Strata connection closed")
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
