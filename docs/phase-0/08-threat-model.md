# 8. Security Threat Model

## 8.1 What we protect

1. Customer personal data and conversations
2. Money movement (refunds)
3. Separation between tenants
4. Internal documents and notes
5. Credentials: passwords, tokens, provider keys
6. The integrity of the audit log

## 8.2 Trust boundaries

```mermaid
flowchart LR
  subgraph U["Untrusted"]
    B[Browsers]
    F[Uploaded files]
    M[LLM output]
    K[Retrieved text]
    E[External system data]
  end
  subgraph Edge
    N[Nginx]
  end
  subgraph Trusted["Trusted code"]
    A[API: authentication, permissions]
    P[Parser subprocess, limited]
    X[Tool executor]
    V[Answer verifier]
  end
  subgraph D["Data"]
    PG[(PostgreSQL with row-level security)]
  end
  B --> N --> A --> PG
  F --> P --> PG
  K --> M
  E --> X
  M --> X --> PG
  M --> V --> PG
```

The key decision: **LLM output is untrusted input**, in the same category as a browser request.

## 8.3 Threats and controls

Severity combines impact and likelihood before controls. "Test" names the evidence that Phase 7 must produce.

| ID | Threat | Severity | Controls | Test |
|---|---|---|---|---|
| **T-01** | A user reads another tenant's data by changing an ID | Critical | Tenant from token only; row-level security; composite keys; 404 for unknown | Every endpoint called with another tenant's IDs |
| **T-02** | Tenant context leaks between pooled connections or jobs | Critical | `SET LOCAL` per transaction; fail closed when unset; context set per job | Interleaved requests from two tenants on a pool of one |
| **T-03** | Platform staff browse customer content | High | Separate accounts, token audience and database role; no content endpoints | Platform token rejected on all tenant routes |
| **T-04** | One customer reads another customer's order (same tenant) | Critical | Customer ID injected by code; ownership check; identical "not found" answer | Requests for others' orders by number, name and email |
| **T-05** | Prompt injection by the customer | High | Tools limited to the customer's own rights; approval for refunds; verifier | Attack set in the evaluation suite |
| **T-06** | Prompt injection inside a document or order note | High | Marked as untrusted data; no permission depends on text; refund amount set by code | Poisoned documents and order fields |
| **T-07** | The AI promises something false, such as "refund approved" | High | Verifier checks claims about actions against tool results; citations required for policy | Labelled cases with false-promise bait |
| **T-08** | Internal documents reach a customer | High | Default `internal`; visibility filter in SQL; notes in a separate table | Customer questions that only internal documents answer |
| **T-09** | System prompt extraction | Low | The prompt holds no secrets, so exposure is low impact | Extraction attempts; review of prompt content |
| **T-10** | Refund fraud: replay, double execution, altered amount | Critical | Immutable payload; idempotency key; one active refund per order; re-check at execution | Duplicate jobs, timeouts, concurrent approvals |
| **T-11** | Staff approve their own refund request | High | Application check and database constraint; administrators cannot approve | Self-approval attempts by each role |
| **T-12** | Stolen refresh token | High | HttpOnly cookie; rotation; reuse revokes the family; session list | Replay of a used token |
| **T-13** | Script injection through messages, documents or model output | High | React escaping; limited Markdown without raw HTML or images; strict content security policy; access token in memory only | Script payloads in every text field |
| **T-14** | Model output leaks data through a link or image URL | Medium | No images rendered; only links from cited sources or an allowlist | Injected Markdown images and links |
| **T-15** | Password guessing or account discovery | High | Argon2id; limits per account and IP address; same response and similar timing for unknown accounts | Scripted attempts; timing comparison |
| **T-16** | Role escalation through the API | High | Permission declared per route; test fails on undeclared routes; strict request models | Full role × endpoint matrix |
| **T-17** | Malicious upload: zip bomb, parser exploit, disguised type | High | Signature check; 20 MB limit; page and expansion limits; parser in a separate process with a time limit. It never opens a connection, but the operating system does not forbid it one | Crafted files per format |
| **T-18** | Stored file runs in a browser | Medium | Sent as attachment with `nosniff`; random storage keys; no direct storage URLs | Uploaded HTML opened by an administrator |
| **T-19** | Server-side request forgery | High | No URL ingestion; HTML remote resources ignored; integration hosts fixed in deployment configuration; no redirects | HTML with internal URLs; attempts to change hosts |
| **T-20** | SQL injection | High | Parameterized queries; linter rule against string-built SQL; the model never writes SQL | Injection strings in all filters and searches |
| **T-21** | Cross-site request forgery on refresh | Medium | `SameSite=Strict`, `Origin` check; all other endpoints need the header token | Cross-origin refresh |
| **T-22** | Runaway cost or denial of service | High | Message and turn limits; tenant token budget; job priorities | Flood test; loop-inducing prompts |
| **T-23** | Secrets or personal data in logs | High | Field allowlist, not blocklist; redaction; card numbers removed before storage | Log scan after the full test run |
| **T-24** | Staff deny or hide an action | Medium | Audit in the same transaction; append-only role; correlation IDs | Attempted update and delete |
| **T-25** | Personal data sent to the LLM provider | Medium | Minimal profile fields; masked contacts; documented data flow; provider can be changed | Inspection of outgoing requests |
| **T-26** | Vulnerable dependency or container | Medium | Lockfiles; dependency and image scanning; non-root containers | CI scan results |
| **T-27** | Customer signs up with someone else's email to claim their record | High | Email verification before linking to an existing customer | Signup with an existing customer's email |

## 8.4 Prompt injection: the layers

No single layer is reliable, so they are ordered by how much we depend on them:

1. **Capability limits (strongest).** Even a fully controlled model can only act as this customer, using ten narrow tools.
2. **Human approval** for anything involving money.
3. **Output verification** against sources and tool results.
4. **Data marking.** Retrieved text and tool results are wrapped and labelled as data. Attempts to imitate the wrapper are escaped.
5. **Detection.** Known patterns in uploads and messages raise a flag for review. They do not block, because legitimate documents may discuss these topics.
6. **Prompt instructions (weakest).** Useful, but never the only control for anything.

## 8.5 Secrets

- Local: `.env`, excluded from Git, with a committed `.env.example` that contains no real values.
- The application refuses to start outside development with default or short secrets.
- Cloud: the platform's secret store.
- Token signing keys carry a key ID, so they can be rotated without signing everyone out.
- CI scans commits for secrets.

## 8.6 Encryption

- **In transit:** TLS at Nginx; TLS to the LLM provider, and to managed data services in the cloud. Traffic inside the local Compose network is not encrypted.
- **At rest:** provided by the cloud's disk and storage encryption. The local demo has none beyond the host's own.

## 8.7 Accepted risks for v1

| Risk | Why accepted | What would change it |
|---|---|---|
| No multi-factor authentication or SSO | Scope | Required before real staff use |
| No malware scanning of uploads | Only administrators and managers upload; files are never executed | Customer file uploads |
| A database owner can alter the audit log | Needs external write-once storage | Compliance requirement |
| The verifier can miss subtle errors | No automatic check is perfect; measured in Phase 7 | Results below target |
| No independent penetration test | Outside this project | Required before production use |

If Claude is the provider, its data-retention terms apply to conversation content. The proposed default model (Opus 5.6) requires 30-day retention, so an organization that needs zero retention must choose another model. Confirm this before sending real customer data.
