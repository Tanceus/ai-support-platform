# 2. Functional and Non-Functional Requirements

Each requirement has an ID, the phase that delivers it, and a testable statement. [STATUS.md](../STATUS.md) tracks progress against these IDs.

## 2.1 Functional requirements

### Module A: Authentication and tenancy

| ID | Requirement | Phase |
|---|---|---|
| FR-A1 | A person can register an organization, which creates the tenant, a default workspace and its first administrator. | 1 |
| FR-A2 | Users log in with organization slug, email and password. Failures never reveal whether the account exists. | 1 |
| FR-A3 | Access tokens last 15 minutes. Refresh tokens rotate on use, and reusing an old one revokes the whole session. | 1 |
| FR-A4 | Every endpoint declares a required permission. A test fails if any route has none and is not on the public list. | 1 |
| FR-A5 | Every tenant-owned row is isolated by database row-level security as well as application filters. | 1 |
| FR-A6 | Administrators can invite, deactivate and change the role of users. The last administrator cannot be removed. | 1 |
| FR-A7 | Customers have accounts linked to one customer record and can see only their own data. | 1 |
| FR-A8 | Passwords are hashed with Argon2id. | 1 |
| FR-A9 | Users can list and revoke their sessions. Deactivating a user revokes all of theirs. | 1 |
| FR-A10 | Administrative changes write an audit record in the same transaction. | 1 |
| FR-A11 | Tenants can have several workspaces (for example, one per brand). Staff see only workspaces they belong to; administrators see all. | 1 |

### Module B: Knowledge base

| ID | Requirement | Phase |
|---|---|---|
| FR-B1 | Accept PDF, DOCX, TXT, MD, HTML and CSV up to 20 MB, validated by content and not only by extension. | 2 |
| FR-B2 | Ingestion runs in the background and reports a stage: `queued`, `extracting`, `chunking`, `embedding`, `ready` or `failed` with a reason. | 2 |
| FR-B3 | Chunking follows document structure (headings, tables, CSV rows) and records heading path and page. | 2 |
| FR-B4 | Uploading a new version keeps the old one live until the new one is ready, then switches atomically. | 2 |
| FR-B5 | Deleting a document removes it from retrieval immediately, and removes chunks, embeddings and the stored file in the background. | 2 |
| FR-B6 | Documents are `public` (usable in customer answers) or `internal` (staff only). The default is `internal`. | 2 |
| FR-B7 | Retrieval combines semantic and keyword search, supports category and date filters, reranks, and returns top-K with sources. | 2 |
| FR-B8 | Administrators can re-index a document or a whole workspace. | 2 |
| FR-B9 | Staff can test a query and see each result's semantic, keyword, fused and rerank scores. | 2 |

### Module C: Answer generation

| ID | Requirement | Phase |
|---|---|---|
| FR-C1 | Follow-up questions are rewritten into standalone search queries using conversation context. | 3 |
| FR-C2 | Every policy claim cites at least one retrieved source. Citations that do not match retrieved context are rejected. | 3 |
| FR-C3 | Order numbers, amounts and dates in an answer must appear in a cited source or tool result. | 3 |
| FR-C4 | When evidence is insufficient, the agent says so, does not guess, and offers escalation. | 3 |
| FR-C5 | Each answer stores a confidence band and the signals behind it. | 3 |
| FR-C6 | If sources contradict each other, the agent does not choose one silently. It escalates and flags the documents. | 3 |
| FR-C7 | Internal documents are excluded from customer retrieval in the database query itself. | 3 |

### Module D: Agent and tools

| ID | Requirement | Phase |
|---|---|---|
| FR-D1 | The ten tools in [§4.3](04-components.md#43-tool-catalogue) are available through one executor. There is no other execution path. | 3–4 |
| FR-D2 | Tool arguments are validated against strict schemas; unknown fields are rejected. | 3 |
| FR-D3 | Tenant and customer identity come from the session, never from model output. | 3 |
| FR-D4 | Every call records arguments (redacted), permission result, outcome, attempts and duration, including denied calls. | 3 |
| FR-D5 | Each tool has a timeout, a retry policy and an idempotency rule. | 3 |
| FR-D6 | Sensitive tools create an approval request and cannot execute directly. | 3, 5 |
| FR-D7 | Administrators can disable a tool for their tenant. | 3 |
| FR-D8 | A turn is limited to 6 model calls, 8 tool calls and 60 seconds. Reaching a limit escalates. | 3 |

### Module E: Integrations

| ID | Requirement | Phase |
|---|---|---|
| FR-E1 | CRM, order and ticketing access goes through typed adapter interfaces. | 4 |
| FR-E2 | The simulators run as a separate HTTP service with authentication and injectable failures. | 4 |
| FR-E3 | Tickets support create, update, assign, priority, status and customer history, with only valid transitions allowed. | 4 |
| FR-E4 | Tickets link to conversations and sync outward. Sync failures retry and are visible. | 4 |
| FR-E5 | Every adapter passes one shared contract test suite. | 4 |

### Module F: Human escalation

| ID | Requirement | Phase |
|---|---|---|
| FR-F1 | Escalation triggers on each rule in [§4.4](04-components.md#44-escalation-rules) and stores a reason code. | 5 |
| FR-F2 | An escalation queue is ordered by priority, then waiting time, and can be filtered. | 5 |
| FR-F3 | An agent can claim a conversation. Two agents cannot claim the same one. | 5 |
| FR-F4 | The AI stops replying as soon as a conversation is waiting for or handled by a human. | 5 |
| FR-F5 | The agent sees full history, AI summary, sources, tool calls and customer context. | 5 |
| FR-F6 | Internal notes are never visible to customers or to the customer-facing AI. | 5 |
| FR-F7 | Approvers can approve or reject with a reason. Approval expires after 72 hours. | 5 |
| FR-F8 | An agent can resolve the conversation or return it to the AI. | 5 |

### Module G: Conversations

| ID | Requirement | Phase |
|---|---|---|
| FR-G1 | Conversations and messages persist, are ordered, and survive reconnects without loss or duplicates. | 3 |
| FR-G2 | Model context is bounded. Older turns are replaced by a stored summary. | 3 |
| FR-G3 | Staff can search conversations by text, status, customer and date. | 5 |
| FR-G4 | Customers can rate a conversation (1–5) and flag individual answers. | 5 |

### Module H: Analytics

| ID | Requirement | Phase |
|---|---|---|
| FR-H1 | Operational, AI and business dashboards cover the metrics in [§2.3](#23-metric-definitions). | 6 |
| FR-H2 | Every metric shows whether it is measured, estimated or simulated. Seeded data is excluded unless selected. | 6 |
| FR-H3 | Reports can be filtered by date and workspace and exported as CSV. | 6 |

### Module I: Audit and observability

| ID | Requirement | Phase |
|---|---|---|
| FR-I1 | Audit records are append-only for the application's database role. | 1 |
| FR-I2 | One correlation ID links the HTTP request, model calls, tool calls, jobs and audit records. | 1, 3 |
| FR-I3 | An audit explorer filters by actor, action, resource, date and correlation ID. | 6 |
| FR-I4 | Logs are structured JSON and contain no message text, tokens or unredacted personal data. | 1 |
| FR-I5 | Prometheus metrics and provisioned Grafana dashboards cover API, AI, tools, jobs and queues. | 6 |

## 2.2 Non-functional requirements

All figures are **targets**. Phase 7 reports the actual measurements with hardware details.

| ID | Area | Target | Verified by |
|---|---|---|---|
| NFR-1 | API latency | p95 < 200 ms for non-AI endpoints at 50 requests/s | Load test |
| NFR-2 | Retrieval latency | p95 < 500 ms with 50,000 chunks, including CPU reranking | Benchmark |
| NFR-3 | Answer latency | p95 < 12 s with a real model; first status event < 1 s | Evaluation, load test |
| NFR-4 | Concurrency | 100 simultaneous chat sessions on one host with the mock provider | Load test |
| NFR-5 | Isolation | No cross-tenant read or write through API, retrieval, tools, jobs or events | Security suite |
| NFR-6 | Durability | An accepted customer message is never lost, even if the worker or model fails | Fault tests |
| NFR-7 | Degradation | If the LLM, Redis or an adapter is down, the user gets a clear message and a route to a human | Fault tests |
| NFR-8 | Recovery | RPO 24 h and RTO 4 h with documented backups, tested by a restore | Restore drill |
| NFR-9 | Accessibility | WCAG 2.2 AA for core flows | Automated checks and keyboard pass |
| NFR-10 | Quality | Backend coverage ≥ 85% overall and ≥ 95% branch in auth, tenancy, tools and approvals | CI |
| NFR-11 | Portability | Local start with one Docker Compose command; no cloud account or LLM key needed | CI smoke test |
| NFR-12 | Privacy | Payment card numbers are redacted before storage; conversation retention is configurable (default 365 days) | Tests |
| NFR-13 | Cost control | Per-tenant daily token budget; reaching it escalates instead of failing silently | Tests |

## 2.3 Metric definitions

Defining these first prevents a dashboard from quietly flattering itself.

| Metric | Definition | Kind |
|---|---|---|
| Resolution rate | Conversations resolved ÷ conversations ended | Measured |
| Automation rate | Resolved with no human message **and** not reopened within 72 h ÷ conversations ended | Measured |
| Human intervention rate | Conversations with a human message or approval ÷ conversations ended | Measured |
| Escalation rate | Conversations escalated ÷ conversations started | Measured |
| No-answer rate | AI turns ending in "insufficient evidence" ÷ AI turns | Measured |
| Tool success rate | Successful calls ÷ permitted calls. Denied calls are reported separately. | Measured |
| Response time | Customer message received to reply visible, split into AI and human | Measured |
| CSAT | Ratings of 4–5 ÷ ratings received, always shown with the response count | Measured; simulated in the demo |
| Cost per conversation | Recorded tokens × a versioned price table | **Estimated** |
| Groundedness (live) | Share of answers passing the automatic verifier | **Estimated**: a proxy, not the truth |
| Retrieval relevance, answer quality, hallucination rate | Scored against labelled data | **Evaluation only**; never shown as live |
