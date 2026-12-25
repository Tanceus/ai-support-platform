# ADR-0001: Modular monolith with a separate worker and simulator

**Status:** Accepted · 2026-12-25

**Context.** The system has many modules but one small team, and refunds, approvals and audit need to change together in one transaction.

**Decision.** One codebase with enforced module boundaries, run as an API process and a worker process. The enterprise simulator is a separate service because it stands in for systems we would not own.

**Alternatives.** Microservices would need distributed transactions for approvals and audit. A single process would let document parsing slow down chat.

**Consequences.** Simple deployment and strong consistency. Boundaries need a CI import check to stay real. All modules share one release cycle.

**Revisit when** ingestion measurably affects chat latency, or embeddings need a GPU.
