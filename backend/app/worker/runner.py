import asyncio
import signal
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field

import structlog
from prometheus_client import Counter, Gauge, Histogram

from app.core.context import correlation_id
from app.core.db import Database
from app.worker import queue
from app.worker.queue import Job, JobDeferred, JobRejected

log = structlog.get_logger()
Handler = Callable[[Job], Awaitable[None]]

JOBS = Counter("jobs_total", "Finished jobs", ["kind", "result"])
JOB_SECONDS = Histogram(
    "job_duration_seconds", "Job duration", ["kind"], buckets=(0.1, 0.5, 1, 2, 5, 10, 30, 60, 120)
)
QUEUE_DEPTH = Gauge("jobs_waiting", "Jobs ready to run", ["kind"])
QUEUE_AGE = Gauge("jobs_oldest_seconds", "Age of the oldest ready job")
DEAD_JOBS = Gauge("jobs_dead", "Jobs that need attention")


@dataclass
class Runner:
    database: Database
    handlers: dict[str, Handler]
    # Called once a job is given up on, so that customers are never left waiting.
    on_dead: dict[str, Handler] = field(default_factory=dict)
    schedule: Callable[[], Awaitable[None]] | None = None

    async def run_one(self, kinds: list[str] | None = None) -> bool:
        job = await queue.claim(self.database, kinds)
        if job is None:
            return False
        token = correlation_id.set(job.correlation_id)
        started = time.perf_counter()
        beat = asyncio.create_task(self._heartbeat(job))
        try:
            await self.handlers[job.kind](job)
            await queue.finish(self.database, job)
            JOBS.labels(job.kind, "done").inc()
        except JobDeferred:
            await queue.defer(self.database, job, 0.5)
        except Exception as exc:
            retry = not isinstance(exc, JobRejected)
            log.error(
                "job_failed", job_kind=job.kind, job_id=job.id, attempt=job.attempts, exc_info=True
            )
            dead = await queue.fail(self.database, job, type(exc).__name__, retry)
            JOBS.labels(job.kind, "dead" if dead else "retry").inc()
            if dead and job.kind in self.on_dead:
                with suppress(Exception):
                    await self.on_dead[job.kind](job)
        finally:
            beat.cancel()
            JOB_SECONDS.labels(job.kind).observe(time.perf_counter() - started)
            correlation_id.reset(token)
        return True

    async def _heartbeat(self, job: Job) -> None:
        while True:
            await asyncio.sleep(queue.LEASE_SECONDS / 3)
            with suppress(Exception):
                await queue.extend(self.database, job)

    async def drain(self, kinds: list[str] | None = None) -> int:
        """Run everything that is ready. Used by tests and command-line tools."""
        count = 0
        while await self.run_one(kinds):
            count += 1
        return count

    async def _loop(self, stop: asyncio.Event, kinds: list[str] | None) -> None:
        while not stop.is_set():
            try:
                busy = await self.run_one(kinds)
            except Exception:
                log.error("queue_unavailable", exc_info=True)
                busy = False
                await asyncio.sleep(2)
            if not busy:
                with suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), 0.25)

    async def _measure(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            with suppress(Exception):
                async with self.database.global_tx() as db:
                    ready = await db.all(
                        """SELECT kind, count(*) AS n, extract(epoch FROM now() - min(run_after))
                           AS age FROM jobs WHERE status = 'queued' AND run_after <= now()
                           GROUP BY kind"""
                    )
                    dead = await db.val("SELECT count(*) FROM jobs WHERE status = 'dead'")
                counts = {r["kind"]: r["n"] for r in ready}
                for kind in self.handlers:
                    QUEUE_DEPTH.labels(kind).set(counts.get(kind, 0))
                QUEUE_AGE.set(max((float(r["age"]) for r in ready), default=0))
                DEAD_JOBS.set(dead)
            with suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), 10)

    async def _schedule(self, stop: asyncio.Event) -> None:
        while self.schedule and not stop.is_set():
            try:
                await self.schedule()
            except Exception:
                log.error("schedule_failed", exc_info=True)
            with suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), 60)

    async def serve(self, chat_slots: int, background_slots: int) -> None:
        """Chat has its own slots, so a large document import cannot delay customers."""
        stop = asyncio.Event()
        for sig in (signal.SIGINT, signal.SIGTERM):
            with suppress(NotImplementedError):
                asyncio.get_running_loop().add_signal_handler(sig, stop.set)
        background = [k for k in self.handlers if k != "agent_turn"]
        loops = [self._loop(stop, ["agent_turn"]) for _ in range(chat_slots)]
        loops += [self._loop(stop, background) for _ in range(background_slots)]
        log.info("worker_started", count=len(loops))
        await asyncio.gather(*loops, self._measure(stop), self._schedule(stop))
