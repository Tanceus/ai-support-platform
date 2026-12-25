# 10. Phased Implementation Plan

## 10.1 Working rules

- Each phase ends with a working system, passing tests, updated docs and an updated [STATUS.md](../STATUS.md).
- Work lands in small, reviewable commits.
- A phase does not start while the previous one has failing tests.
- The mock provider and simulator are used by default, so no phase before 7 needs a paid service.

## 10.2 Phases

### Phase 1: Foundation

**Build:** repository, Compose environment, FastAPI and React skeletons, migrations from the reference schema, authentication, roles, invitations, workspaces, audit log, structured logging, health checks, first CI pipeline.

**Done when:**
- One command starts the system on a clean machine.
- A person can register, log in, invite a colleague and change their role in the browser.
- Isolation tests pass on real PostgreSQL, and every route has a declared permission.
- Reusing a refresh token revokes the session.

### Phase 2: Knowledge platform

**Build:** upload, parsing for six formats, chunking, embeddings, versions, deletion, hybrid retrieval, reranking, knowledge screens, search tester, sample documents for both tenants.

**Done when:**
- All six formats ingest, and malformed files fail with a clear reason.
- A new version replaces the old one without a gap.
- A first retrieval benchmark reports recall for each stage: semantic, keyword, fused, reranked.
- The filtered vector search question in [§5.5](05-database.md#55-vector-search) is settled by measurement.

### Phase 3: AI orchestration

**Build:** provider interface, Claude and mock providers, job worker, turn pipeline, tool executor, knowledge tools, verification, confidence, summaries, live events, customer chat screen.

**Done when:**
- Scenarios S4 and S7 pass with the mock.
- Killing the worker mid-turn loses no message and repeats no action.
- Denied and malformed tool calls are recorded and have no effect.

### Phase 4: Enterprise integrations

**Build:** simulator service with injectable failures; CRM, order and ticketing adapters; remaining tools; ticket lifecycle, sync and screens; Northwind and Contoso data.

**Done when:**
- Scenarios S1, S2, S6 and S8 pass end to end.
- One contract test suite covers every adapter, including timeouts and unknown outcomes.
- A ticketing outage does not affect the customer.

### Phase 5: Human escalation

**Build:** escalation rules, queue, claiming, agent workspace, notes, approvals, refund execution, resolution, feedback, conversation search.

**Done when:**
- Scenarios S3 and S5 pass.
- Concurrent claims and approvals have exactly one winner.
- A refund that times out is never issued twice.
- The AI never replies after a takeover, including mid-turn.

### Phase 6: Analytics and audit

**Build:** three dashboards, metric labels, CSV export, audit explorer, Prometheus metrics, Grafana dashboards, alerts.

**Done when:**
- Dashboard numbers match hand-checked queries on a known dataset.
- One correlation ID traces a conversation from request to refund.

### Phase 7: Security and reliability

**Build:** evaluation dataset and runner, security suite for every threat, fault tests, load tests, tuning.

**Evaluation dataset:** about 150 cases across the nine requested categories, split 40% for tuning and 60% held out. Thresholds are tuned only on the first part and reported only on the second.

**Done when:**
- Each threat T-01 to T-27 has a passing test or a documented exception.
- Evaluation, security and load reports are published with method, hardware and limitations.
- Targets that were missed are listed as missed.

### Phase 8: Deployment

**Build:** production images, cloud configuration, deployment pipeline, backup and restore scripts, runbook, demo guide.

**Done when:**
- A restore from backup has been carried out and timed.
- The system runs in the cloud with a smoke test, **or** the documentation states clearly that it has only run locally.

## 10.3 Order and dependencies

```mermaid
flowchart LR
  P1[1 Foundation] --> P2[2 Knowledge]
  P1 --> P4a[4 Simulator and adapters]
  P2 --> P3[3 AI orchestration]
  P3 --> P4b[4 Remaining tools]
  P4a --> P4b
  P4b --> P5[5 Escalation]
  P5 --> P6[6 Analytics]
  P6 --> P7[7 Security and evaluation]
  P7 --> P8[8 Deployment]
```

Security tests are written with each feature. Phase 7 completes and reports on them; it is not where security begins.

## 10.4 Main risks

| Risk | Effect | Response |
|---|---|---|
| Scope is very large | Many shallow features | Phase gates; scenarios S1 to S8 take priority over extra screens |
| Synthetic evaluation data is too easy | Results look better than reality | Held-out set, hard cases, limitations stated |
| CPU reranking is slow | Misses the latency target | Benchmark in Phase 2; reduce candidates |
| Verifier rejects good answers | Too many escalations | Measure false rejections; tune on the development split |
| Provider API changes | Broken turns | Contract tests; pinned SDK; mock keeps development going |
| Model images are large | Slow builds and CI | CPU-only packages; cached layers; hash embeddings in unit tests |

## 10.5 What is needed from you

| Need | Phase | Without it |
|---|---|---|
| Docker Desktop running | 1 | Database and end-to-end tests cannot run |
| Claude API access and a spending limit | 7 (optional from 3) | Only mock results; no answer-quality figures |
| GitHub repository | 1 (optional) | CI is written, but never proven to run |
| Cloud account and budget | 8 | Local deployment only |
