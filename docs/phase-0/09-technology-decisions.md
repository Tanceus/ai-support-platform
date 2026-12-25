# 9. Technology Decisions and Trade-offs

## 9.1 Decisions that shape the system

Each links to a full record with alternatives and the condition for revisiting it.

| ADR | Decision | What we give up |
|---|---|---|
| [0001](../adr/0001-modular-monolith.md) | Modular monolith plus worker | Independent releases per module |
| [0002](../adr/0002-tenant-isolation.md) | Shared tables, row-level security, composite keys | One login across several tenants |
| [0003](../adr/0003-postgres-job-queue.md) | PostgreSQL job queue instead of Redis | An off-the-shelf queue library |
| [0004](../adr/0004-own-agent-loop.md) | Our own bounded agent loop | Less code through a framework or hosted agent |
| [0005](../adr/0005-verified-answers-over-token-streaming.md) | Verify first, then show | Word-by-word streaming |
| [0006](../adr/0006-hybrid-retrieval.md) | Hybrid search inside PostgreSQL, local models | Specialized search engine quality and scale |
| [0007](../adr/0007-refund-approval.md) | AI can never execute refunds | Fully automatic refunds |
| [0008](../adr/0008-server-sent-events.md) | Server-Sent Events | Two-way live connection |
| [0009](../adr/0009-object-storage.md) | SeaweedFS instead of MinIO | A more familiar tool |
| [0010](../adr/0010-sql-first-data-access.md) | SQL migrations and queries instead of ORM models | Generated migrations and queries |

## 9.2 Stack

Your preferred stack is kept throughout. Two choices narrow it: Redis is not used as the job queue (ADR-0003), and the usual local S3 server, MinIO, is avoided (ADR-0009).

| Area | Choice | Reason |
|---|---|---|
| Backend | Python 3.13, FastAPI, Pydantic, SQLAlchemy (async), Alembic | As requested; typed end to end |
| Frontend | React, TypeScript, Vite, Tailwind, React Query, React Router | As requested; API types are written by hand |
| Database | PostgreSQL 18 with pgvector 0.8 or later | Iterative scan is needed for filtered vector search |
| Cache and events | Redis | Holds only data that can be lost |
| Python tooling | uv, Ruff, mypy (strict), import-linter | Fast; enforces module boundaries |
| Backend tests | pytest, against the Compose databases | Row-level security must be tested on real PostgreSQL |
| Frontend tests | Vitest, Testing Library | Unit and component |
| Load tests | Own script (`evals/load.py`) | It follows the live stream as the web app does and starts its own copy of the system |
| Document parsing | pypdf, python-docx, and an HTML parser with sanitizing | Permissive licences; scanned PDFs are not supported |
| Password hashing | Argon2id | Current recommended default |

Exact versions are pinned in lockfiles in Phase 1, after checking compatibility.

## 9.3 Model choice and cost

The model is set by configuration, separately for each purpose (agent, verify, summarize). Query rewriting has no call of its own: the agent writes the search query itself. **Proposed default: Claude Opus 5.6** for the agent. Changing it is a configuration change that the evaluation suite can judge.

**This is an estimate, not a measurement.** It assumes 3 model calls per customer message, 15,000 input and 1,500 output tokens in total, no caching, and 4 messages per conversation.

| Model | Price per million tokens (input / output) | Per message | Per conversation | One evaluation run (150 cases) |
|---|---|---|---|---|
| Claude Opus 5.6 | $4.00 / $20.00 | $0.090 | $0.36 | $13.50 |
| Claude Sonnet 5.6 | $2.00 / $10.00 | $0.045 | $0.18 | $6.75 |
| Claude Haiku 5.5 | $0.10 / $0.50 | $0.002 | $0.009 | $0.34 |
| Mock | – | $0 | $0 | $0 |

Prices are Anthropic's list prices as of December 2026. The gap between the largest and smallest model is about 40 times, so Phase 7 runs the same evaluation on more than one model if you approve the spend. Prompt caching should reduce the input cost; how much will be measured.

## 9.4 What the mock provider can and cannot show

The mock follows fixed rules, so tests are free and repeatable. It proves that the **platform** is correct: permissions, approvals, escalation, retries, isolation.

It says **nothing about answer quality**. Correctness, faithfulness and real latency need a real model. Reports will always name the provider, and mock results will never be presented as AI quality.
