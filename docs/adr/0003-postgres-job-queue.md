# ADR-0003: PostgreSQL as the job queue

**Status:** Accepted · 2026-12-25

**Context.** A customer message and its AI turn must be saved together, as must an approval and its refund job. With a Redis queue, a crash between the two writes loses the job or runs it for data that was rolled back.

**Decision.** A `jobs` table claimed with `FOR UPDATE SKIP LOCKED`, with leases, retries and a dead state. Redis is used only for data that can be lost: rate limits and live-event fan-out.

**Alternatives.** Celery or another Redis-based queue is mature but needs an outbox table to be safe, which is most of this design anyway.

**Consequences.** No lost or phantom jobs, and jobs can be inspected with SQL. We own a small amount of queue code, which needs careful tests. Throughput is limited to what PostgreSQL handles, far above the v1 target.

**Revisit when** sustained load exceeds several hundred jobs per second.
