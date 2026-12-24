"""Fenced external-run lifecycle and bounded, content-free diagnostics."""
from __future__ import annotations

import asyncio
import time
import anyio
from collections import deque
from contextlib import contextmanager
from datetime import UTC, datetime
from starlette.responses import Response

from . import database, gpu_devices

TERMINAL = frozenset({"finished", "failed", "expired"})
RECENT = deque(maxlen=256)


async def finish_cleanup(awaitable):
    """Keep the guard until finalization completes, even under repeated cancellation."""
    task = asyncio.ensure_future(awaitable)
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    result = task.result()
    if cancelled:
        raise asyncio.CancelledError
    return result


class ClientDisconnected(Exception):
    pass


async def until_disconnect(awaitable, disconnected):
    """Cancel a pending acquisition on disconnect, awaiting fenced cleanup.

    The request body must already be consumed before polling ASGI receive.
    A completed operation wins a simultaneous disconnect; its normal lease
    expiry/release rules apply. Never leave a detached prepare task running.
    """
    async def watch():
        while not await disconnected():
            await asyncio.sleep(0.1)
    operation = asyncio.ensure_future(awaitable)
    watcher = asyncio.create_task(watch())
    try:
        done, _ = await asyncio.wait({operation, watcher}, return_when=asyncio.FIRST_COMPLETED)
        if operation in done:
            return await operation
        await watcher  # propagate observer failures, never assume completion
        operation.cancel()
        try:
            await finish_cleanup(operation)
        except asyncio.CancelledError:
            pass
        raise ClientDisconnected
    finally:
        watcher.cancel()
        if not operation.done():
            operation.cancel()
        async def settle():
            await asyncio.gather(operation, watcher, return_exceptions=True)
        await finish_cleanup(settle())


class AdmittedResponse(Response):
    """Transfer the response fence to ASGI, including stream cancellation cleanup."""
    def __init__(self, response, guard):
        self.response, self.guard = response, guard
        self.status_code, self.raw_headers = response.status_code, response.raw_headers
        self.background = None

    async def __call__(self, scope, receive, send):
        try:
            await self.response(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await finish_cleanup(self.guard.__aexit__(None, None, None))


class LeaseConflict(Exception):
    def __init__(self, code: str, retryable: bool = False):
        self.code, self.retryable = code, retryable
        super().__init__(code)


@contextmanager
def stage(record, name):
    started = time.monotonic()
    try:
        yield
    finally:
        record["stages_ms"][name] = round((time.monotonic() - started) * 1000, 3)


async def operate(*, owner, acquisition_id, operation, epoch, ttl, runtime, model,
                  prepare, keepalive, drain, idle, abort_prepare=None):
    """Callbacks run under the owner guard; no prompts, IDs or secrets in traces.

    An acquisition nonce permits explicit new work under a process-wide run ID.
    Legacy callers use 'legacy' and must choose a fresh run ID after release.
    """
    record = {"operation": operation, "runtime": runtime, "stages_ms": {},
              "at": datetime.now(UTC).isoformat(), "outcome": "error"}
    started = time.monotonic()
    try:
        if operation == "release":
            await database.request_agent_run_cancel(owner, acquisition_id, epoch)
        wait = time.monotonic()
        async with database.agent_run_guard(owner):
            record["stages_ms"]["lifecycle_wait"] = round((time.monotonic() - wait) * 1000, 3)
            state = await database.get_agent_run_lease(owner, acquisition_id)
            if state and state["state"] in TERMINAL:
                if operation == "release":
                    record["outcome"] = "already_released"
                    return {"status": "released", "released": True, "already_inactive": True}
                raise LeaseConflict("agent_run_finished")
            if epoch is not None and (state is None or state["epoch"] != epoch):
                raise LeaseConflict("agent_run_generation_mismatch")

            async def save(status, generation):
                await database.put_agent_run_lease(owner, acquisition_id, status, generation, runtime, model)

            if operation == "release":
                # A release arriving before its delayed acquire is still final.
                if state is None:
                    await save("finished", None)
                    record["outcome"] = "already_released"
                    return {"status": "released", "released": True, "already_inactive": True}
                generation = state["epoch"]
                current = await database.renew_scheduler_owner(owner, ttl, generation)
                if not current.get("acquired"):
                    await save("finished", generation)
                    record["outcome"] = "already_released"
                    return {"status": "released", "released": True, "already_inactive": True}
                await save("releasing", generation)
                # Never report release or allow another model before confirmed drain.
                with stage(record, "response_drain"):
                    async with database.agent_run_admission_guard(owner):
                        with stage(record, "drain"):
                            await drain()
                        with stage(record, "release"):
                            await idle()
                            released = await database.release_scheduler_owner(owner, generation)
                            if not (released or {}).get("released"):
                                raise LeaseConflict("agent_run_generation_mismatch")
                            await save("finished", generation)
                record["outcome"] = "released"
                return {"status": "released", "released": True, "generation": generation}

            if state is not None:
                if state["state"] != "active":
                    raise LeaseConflict("agent_run_recovery_required")
                with stage(record, "renew"):
                    lease = await database.renew_scheduler_owner(owner, ttl, state["epoch"])
                if not lease.get("acquired"):
                    await save("expired", state["epoch"])
                    raise LeaseConflict("agent_run_lease_lost")
                with stage(record, "keepalive"):
                    await keepalive()
                record["outcome"] = "renewed"
                return {"status": "active", "generation": state["epoch"], "renewed": True,
                        "lease_expires_at": lease.get("lease_expires_at")}
            if operation == "renew":
                raise LeaseConflict("agent_run_lease_missing")
            # Another acquisition nonce may still own the same process/model ID.
            current = await database.get_scheduler_owner(gpu_devices.group_of(owner))
            if (current and current["owner"] == owner
                    and current["lease_expires_at"] > datetime.now(UTC)):
                raise LeaseConflict("agent_run_acquisition_active")
            with stage(record, "acquire"):
                lease = await database.acquire_scheduler_owner(owner, ttl)
            if not lease.get("acquired"):
                raise LeaseConflict("scheduler_busy", retryable=True)
            generation = lease["epoch"]
            try:
                await save("starting", generation)
                with stage(record, "runtime_prepare"):
                    async def cancel_requested():
                        row = await database.get_agent_run_lease(owner, acquisition_id)
                        return bool(row and row['epoch'] == generation and row['state'] == 'cancel_requested')
                    # Explicit DELETE works across replicas and even when a
                    # proxy keeps the original acquire connection open.
                    await until_disconnect(prepare(), cancel_requested)
                await save("active", generation)
            except BaseException:
                # A failed preparation may still own a child: drain before release.
                async def cleanup():
                    await save("releasing", generation)
                    # Idle/loaded status cannot prove that a pending start was
                    # cancelled. Use the authenticated runtime cancellation hook
                    # while still holding this owner's guard and GPU lease.
                    await (abort_prepare or drain)()
                    await database.release_scheduler_owner(owner, generation)
                    await save("failed", generation)
                await finish_cleanup(cleanup())
                raise
            record["outcome"] = "acquired"
            return {"status": "active", "generation": generation, "renewed": False,
                    "lease_expires_at": lease.get("lease_expires_at")}
    except LeaseConflict as exc:
        record["outcome"] = exc.code
        raise
    finally:
        record["wall_ms"] = round((time.monotonic() - started) * 1000, 3)
        RECENT.append(record)
