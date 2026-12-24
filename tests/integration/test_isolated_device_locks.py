"""Run in a private loopback-only network with disposable Postgres and Redis; no models."""
import asyncio
import os
import unittest
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock


@unittest.skipUnless(os.getenv("B1_DISPOSABLE_GPU_LOCK_TEST") == "1", "requires isolated disposable stores")
class DeviceLockIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_device_leases_queues_and_reservations(self):
        from app import database as db, gpu_devices as devices, main
        from app.executor import GpuJobRunner
        from redis.asyncio import Redis

        self.assertEqual(os.listdir("/sys/class/net"), ["lo"])
        import asyncpg
        temporary = "b1_disposable_" + uuid.uuid4().hex
        admin = await asyncpg.connect("postgresql://postgres@127.0.0.1/postgres")
        self.addAsyncCleanup(admin.close)
        await admin.execute(f"CREATE DATABASE {temporary}")
        self.addAsyncCleanup(admin.execute, f"DROP DATABASE {temporary}")
        db.configure_engine("postgresql+asyncpg://postgres@127.0.0.1/" + temporary)
        self.addAsyncCleanup(db.engine.dispose)
        redis = Redis(host="127.0.0.1", decode_responses=True)
        self.addAsyncCleanup(redis.aclose)
        db.configure_scheduler_redis(redis)
        await db.init_schema()
        b1, p40 = devices.GROUPS
        local = devices.LeaseOwner.for_runtime("local-chat", "strata")
        remote = devices.LeaseOwner.for_runtime("remote-video", "lan-p40-media")
        self.assertNotEqual(db.scheduler_key(local), db.scheduler_key(remote))
        self.assertEqual(db.scheduler_key(local), "gpu")
        first, second = await asyncio.gather(*(db.acquire_scheduler_owner(owner, 60) for owner in (local, remote)))
        self.assertTrue(first["acquired"] and second["acquired"])
        self.assertTrue(all(lease["active"] for lease in (await main.scheduler_lease_snapshot())["scheduler_leases"].values()))
        self.assertEqual(len(await redis.keys("b1-ai-hub:scheduler:*")), 2)
        for group, owner, row in ((b1, local, first), (p40, remote, second)):
            contender = devices.LeaseOwner("another", group)
            self.assertFalse((await db.acquire_scheduler_owner(contender, 60))["acquired"])
            self.assertFalse((await db.renew_scheduler_owner(contender, 60))["renewed"])
            self.assertFalse((await db.release_scheduler_owner(contender, row["epoch"]))["released"])
            self.assertFalse((await db.release_scheduler_owner(owner, row["epoch"] + 1))["released"])
            self.assertTrue((await db.renew_scheduler_owner(owner, 60, row["epoch"]))["renewed"])
        self.assertTrue((await db.release_scheduler_owner(local, first["epoch"]))["released"])
        snapshot = await main.scheduler_lease_snapshot()
        self.assertFalse(snapshot["scheduler_leases"][b1]["active"])
        self.assertEqual(snapshot["scheduler_lease"]["owner"], remote)
        self.assertTrue((await db.release_scheduler_owner(remote, second["epoch"]))["released"])

        for group in devices.GROUPS:
            contenders = [devices.LeaseOwner("racer-" + str(i), group) for i in range(12)]
            rows = await asyncio.gather(*(db.acquire_scheduler_owner(owner, 60) for owner in contenders))
            self.assertEqual(sum(r["acquired"] for r in rows), 1)
            idx = next(i for i, r in enumerate(rows) if r["acquired"])
            self.assertEqual(rows[idx]["id"], devices.LEASE_IDS[group])
            self.assertTrue((await db.release_scheduler_owner(contenders[idx], rows[idx]["epoch"]))["released"])
        for runtime in ("strata", "lan-p40-media"):
            await db.insert_job(dict(id=runtime, correlation_id=runtime, owner_id="peer", modality="llm",
                                     operation="chat", model_alias="synthetic", resolved_model_version="sample@1",
                                     runtime=runtime, state="queued"))
        until = datetime.now(tz=UTC) + timedelta(seconds=90)
        await db.insert_runtime_reservation(dict(id="p40", owner_id="reserved", runtime="lan-p40-media",
            model_alias="synthetic", resolved_model_version="sample@1", duration_seconds=90, expires_at=until))
        self.assertFalse((await db.runtime_reservation_gate("peer", "lan-qwen-worker", "sample@1",
                                                          devices.peers("lan-qwen-worker")))["allowed"])
        self.assertTrue((await db.runtime_reservation_gate("peer", "strata", "sample@1",
                                                         devices.peers("strata")))["allowed"])
        runners = [GpuJobRunner(Path("/tmp"), device_group=g) for g in devices.GROUPS]
        for runner in runners:
            runner.run_claimed_job = AsyncMock(return_value=True)
        self.assertFalse(await runners[1].run_once())
        self.assertTrue(await runners[0].run_once())
        await db.cancel_runtime_reservation("p40")
        self.assertTrue(await runners[1].run_once())
        self.assertEqual([r.run_claimed_job.await_args.args[0]["id"] for r in runners], ["strata", "lan-p40-media"])

        attempts = [db.insert_runtime_reservation(dict(
            id=f"reserve-{n}", owner_id=f"user-{n}", runtime=runtime, model_alias="synthetic",
            resolved_model_version="sample@1", duration_seconds=90, expires_at=until,
        )) for n, runtime in enumerate(["strata", "lan-p40-media", "localai", "lan-qwen-worker"] * 4)]
        results = await asyncio.gather(*attempts, return_exceptions=True)
        self.assertEqual(sum(isinstance(x, devices.ReservationConflict) for x in results), 14, results)
        rows = [x for x in results if isinstance(x, dict)]
        self.assertCountEqual([devices.DEVICE_GROUP_BY_RUNTIME[x["runtime"]] for x in rows], devices.GROUPS)


if __name__ == "__main__":
    unittest.main()
