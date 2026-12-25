"""Job queue in PostgreSQL. Jobs are added in the caller's transaction, so none is lost."""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from app.core.context import current_correlation_id
from app.core.db import Database, Db

LEASE_SECONDS = 45  # a crashed worker's jobs start again after this time
CHAT, NORMAL, BACKGROUND = 10, 50, 100


@dataclass(frozen=True)
class Job:
    id: UUID
    tenant_id: UUID
    kind: str
    payload: dict[str, Any]
    attempts: int
    max_attempts: int
    correlation_id: UUID

    @property
    def last_attempt(self) -> bool:
        return self.attempts >= self.max_attempts


class JobRejected(Exception):
    """The job can never succeed, so retrying is pointless."""


class JobDeferred(Exception):
    """Not yet possible. Try again soon, without counting an attempt."""


async def defer(database: Database, job: Job, delay_s: float) -> None:
    async with database.global_tx() as db:
        await db.run(
            """UPDATE jobs SET status = 'queued', lease_until = NULL, attempts = attempts - 1,
                      run_after = now() + make_interval(secs => :delay)
               WHERE id = :i AND attempts = :a AND status = 'running'""",
            delay=delay_s,
            i=job.id,
            a=job.attempts,
        )


async def enqueue(
    db: Db,
    kind: str,
    payload: dict[str, Any],
    *,
    dedupe_key: str | None = None,
    priority: int = NORMAL,
    delay_s: float = 0,
    max_attempts: int = 5,
) -> None:
    await db.run(
        """INSERT INTO jobs (tenant_id, kind, payload, dedupe_key, priority, max_attempts,
                             run_after, correlation_id)
           VALUES (:t, :kind, CAST(:payload AS jsonb), :key, :prio, :max,
                   now() + make_interval(secs => :delay), :cid)
           ON CONFLICT (tenant_id, kind, dedupe_key) DO NOTHING""",
        t=db.tenant_id,
        kind=kind,
        payload=payload,
        key=dedupe_key,
        prio=priority,
        max=max_attempts,
        delay=float(delay_s),
        cid=current_correlation_id(),
    )


async def claim(database: Database, kinds: list[str] | None = None) -> Job | None:
    """Take the next job. A running job whose lease has expired belonged to a crashed worker."""
    async with database.global_tx() as db:
        row = await db.one(
            """UPDATE jobs SET status = 'running', attempts = attempts + 1,
                      lease_until = now() + make_interval(secs => :lease)
               WHERE id = (
                 SELECT id FROM jobs
                 WHERE ((status = 'queued' AND run_after <= now())
                        OR (status = 'running' AND lease_until < now()))
                   AND (CAST(:kinds AS text[]) IS NULL OR kind = ANY (CAST(:kinds AS text[])))
                 ORDER BY priority, run_after LIMIT 1 FOR UPDATE SKIP LOCKED)
               RETURNING id, tenant_id, kind, payload, attempts, max_attempts, correlation_id""",
            lease=float(LEASE_SECONDS),
            kinds=kinds,
        )
    return Job(**row) if row else None


async def extend(database: Database, job: Job) -> bool:
    """False means another worker took over after our lease ran out."""
    async with database.global_tx() as db:
        return bool(
            await db.run(
                """UPDATE jobs SET lease_until = now() + make_interval(secs => :lease)
                   WHERE id = :i AND attempts = :a AND status = 'running'""",
                lease=float(LEASE_SECONDS),
                i=job.id,
                a=job.attempts,
            )
        )


async def finish(database: Database, job: Job) -> None:
    async with database.global_tx() as db:
        await db.run(
            """UPDATE jobs SET status = 'done', lease_until = NULL
               WHERE id = :i AND attempts = :a AND status = 'running'""",
            i=job.id,
            a=job.attempts,
        )


async def fail(database: Database, job: Job, error: str, retry: bool) -> bool:
    """Schedule a retry with growing delay, or mark the job dead. Returns True when dead."""
    dead = not retry or job.last_attempt
    async with database.global_tx() as db:
        await db.run(
            """UPDATE jobs SET status = :s, lease_until = NULL, last_error = :e,
                      run_after = now() + make_interval(secs => :delay)
               WHERE id = :i AND attempts = :a AND status = 'running'""",
            s="dead" if dead else "queued",
            e=error[:200],
            delay=float(min(300, 2**job.attempts)),
            i=job.id,
            a=job.attempts,
        )
    return dead
