# 3. System Architecture

## 3.1 Shape

A **modular monolith**: one Python codebase, run as two processes (API and worker). A small separate service simulates the enterprise systems, so adapters face real network calls, authentication and failures.

```mermaid
flowchart TB
  subgraph Clients
    CW[Customer chat]
    SW[Staff dashboard]
  end

  NG[Nginx<br/>TLS, static files, body limits]

  subgraph App["Application (one codebase)"]
    API[API process<br/>FastAPI]
    WK[Worker process<br/>AI turns, ingestion,<br/>refunds, ticket sync]
  end

  subgraph Data
    PG[(PostgreSQL + pgvector<br/>system of record, job queue)]
    RD[(Redis<br/>rate limits, live events)]
    S3[(S3-compatible storage<br/>original documents)]
  end

  subgraph External
    LLM[LLM provider<br/>Claude or mock]
    SIM[Enterprise simulator<br/>CRM, orders, ticketing]
  end

  subgraph Observability
    PR[Prometheus]
    GR[Grafana]
  end

  CW --> NG
  SW --> NG
  NG --> API
  API --> PG
  API --> RD
  API --> S3
  WK --> PG
  WK --> RD
  WK --> S3
  WK --> LLM
  WK --> SIM
  API -->|customer lookup| SIM
  PR -->|scrape| API
  PR -->|scrape| WK
  GR --> PR
```

## 3.2 Module boundaries

```mermaid
flowchart LR
  subgraph Interface
    R[api/v1 routers]
    J[worker handlers]
  end
  subgraph Domain modules
    ID[identity]
    TN[tenancy]
    CV[conversations]
    KN[knowledge]
    RT[retrieval]
    AO[ai_orchestration]
    TL[tools]
    ES[escalation]
    TK[ticketing]
    AN[analytics]
    AU[audit]
  end
  subgraph Adapters
    LP[llm providers]
    CR[crm, orders, ticketing]
    ST[object storage]
    EM[embeddings, reranker]
  end
  R --> ID & CV & KN & TK & ES & AN & AU
  J --> AO & KN & TK & ES
  AO --> RT & TL & CV & ES
  AO --> LP
  TL --> TK & ES & CR
  TL --> RT
  TK --> CR
  KN --> ST & EM
  RT --> EM
  ID --> TN
  ID & CV & KN & TL & TK & ES --> AU
```

Rules, checked in CI by an import linter:

- Routers and worker handlers contain no business logic.
- Modules call each other through their `service` interface and never read another module's tables. Analytics is the one exception: it has read-only access.
- Domain modules depend on adapter *interfaces*. Concrete adapters are chosen once, at start-up.
- `ai_orchestration` cannot import adapters for business systems. Its only path to them is `tools`.

## 3.3 Repository layout

```text
backend/
  app/
    api/v1/            routers, request and response models
    core/              config, errors, logging, security, database session
    modules/<name>/    models, repository, service, schemas
    adapters/          llm/, crm/, orders/, ticketing/, storage/, embeddings/
    worker/            job loop and handlers
  migrations/          Alembic
  tests/               unit, integration, security, contract, e2e
simulator/             CRM, order and ticketing HTTP service
frontend/              React application
evals/                 datasets, runner, reports
deploy/                Compose, Nginx, Prometheus, Grafana, cloud
docs/                  this documentation, ADRs, status
```

## 3.4 How an AI turn works

The turn is a **fixed pipeline with one bounded agent loop inside it**. Safety steps are ordinary code, so the model cannot skip them.

```mermaid
flowchart TD
  A[Customer message saved<br/>+ job queued in same transaction] --> B{Pre-checks<br/>human requested? AI allowed?<br/>budget left?}
  B -->|escalate| H[Escalate with reason]
  B -->|continue| C[Build bounded context<br/>summary + recent turns]
  C --> D[Agent loop<br/>max 6 model calls, 8 tool calls]
  D <-->|tool request / result| T[Tool executor]
  D --> E[Structured answer<br/>+ source IDs]
  E --> F{Verify<br/>sources, facts, support}
  F -->|fail, first time| D
  F -->|fail again| H
  F -->|insufficient evidence| N[Say so and offer a human]
  F -->|pass| G{Still AI's conversation?}
  G -->|yes| K[Save and deliver]
  G -->|no, human took over| X[Discard answer]
```

Consequences of this design:

- **The answer is shown after verification, not streamed word by word.** Streaming would show unverified claims and then withdraw them. Progress events ("Checking your order…") cover the wait. See [ADR-0005](../adr/0005-verified-answers-over-token-streaming.md).
- **A human can take over mid-turn.** The final check runs under a row lock on the conversation, so an AI reply can never arrive after a takeover.
- **A crash loses nothing.** The message and its job are saved together. If a worker dies, its lease expires and another worker retries the turn. Idempotency keys stop tools from acting twice.

## 3.5 Retrieval pipeline

1. **Rewrite** the message into a standalone query. This is skipped for a first message.
2. **Filter** in SQL by tenant, workspace, `ready` version, not deleted, and visibility allowed for the caller.
3. **Search** semantically (cosine, top 40) and by keyword (PostgreSQL full-text, top 40).
4. **Fuse** by reciprocal rank (k = 60). This avoids comparing two unrelated score scales.
5. **Rerank** the top 12 with a cross-encoder. A passage is used if the reranker scores it above 0.001 or its similarity is at least 0.66. Both limits were [measured](../../evals/reports/retrieval.json), not guessed.
6. **Drop** results below the relevance threshold. If none remain, that is the no-answer signal.
7. **Assemble** up to 6 chunks and 3,000 tokens, de-duplicated, with labels `S1`…`S6`.

The numbers are starting points, to be tuned on the development split in Phase 7.

**Confidence** is `high`, `medium` or `low`. It comes from the top rerank score, the number of supporting chunks, and the verifier result. The model's own opinion of its confidence is not used, because self-reports are poorly calibrated.

## 3.6 Context management

| Part | Budget (tokens) | Notes |
|---|---|---|
| System policy and tool definitions | ~2,500 | Stable prefix, suitable for prompt caching |
| Conversation summary | 500 | Regenerated when more than 12 messages are unsummarized |
| Recent messages | 3,000 | Newest first until the budget is full |
| Retrieved sources | 3,000 | Wrapped and marked as untrusted data |
| Tool results in this turn | 4,000 | Truncated per tool |

Summaries carry over facts and open requests, never permissions. "The customer was verified" in a summary has no effect; identity always comes from the session.

Some current Claude models reject a request whose earlier history was edited after they produced reasoning blocks. The loop is therefore **append-only within a turn**. Each new turn is rebuilt from stored plain text, without old reasoning blocks. A provider contract test covers this in Phase 3.

## 3.7 Failure behaviour

| Failure | What the customer sees | What the system does |
|---|---|---|
| LLM down or rate-limited | "I'm having trouble right now. I've passed this to our team." | Retry with backoff, open the breaker, create a ticket, escalate |
| LLM declines or returns invalid output | Same as above | Never runs tool calls from an invalid response; one retry, then escalate |
| Order or CRM system down | "I can't check that right now." | Retry reads twice, open the breaker, create a ticket |
| Refund call times out | Nothing changes: "being processed" | Look up the result by idempotency key **before** any retry |
| Ticketing system down | Nothing | Ticket is stored locally; sync retries |
| Redis down | Live updates fall back to polling | Login and AI limits use a stricter in-process limiter; no data is lost |
| Worker down | "Still working on it" | Jobs wait; an alert fires on queue age |
| Object storage down | Chat is unaffected | Uploads return 503; ingestion retries |
| PostgreSQL down | Maintenance message | Readiness fails; no degraded mode is attempted |

## 3.8 Deployment

**Local and demo:** Docker Compose runs Nginx, API, worker, simulator, PostgreSQL, Redis, S3-compatible storage, Prometheus and Grafana.

**Cloud (Phase 8, needs your account):** the same images on one container host or a managed container service, with managed PostgreSQL that supports pgvector, managed Redis and managed object storage. The provider is chosen at Phase 8.

**When to split a service out.** Not before one of these is measured: ingestion slows down chat; embedding work needs a GPU; or a team needs to release a module on its own schedule. Ingestion is the likely first candidate.
