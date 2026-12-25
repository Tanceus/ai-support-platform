# 5. Database Schema and ER Diagram

The full definition is in [schema.sql](schema.sql): 29 tables with constraints, indexes, roles and row-level security. This page explains it.

**Validation so far:** the file was loaded into an embedded PostgreSQL 19.0 build (PGlite) with pgvector 1.0.0, and 18 checks passed. They cover tenant isolation, approval constraints, audit immutability and job access. The server version we deploy will be tested again in Phase 1.

## 5.1 ER diagram: identity and knowledge

```mermaid
erDiagram
  tenants ||--|| tenant_settings : configures
  tenants ||--o{ workspaces : has
  tenants ||--o{ users : has
  tenants ||--o{ customers : has
  tenants ||--o{ invitations : has
  customers |o--o| users : "logs in as"
  users ||--o{ sessions : has
  users ||--o{ invitations : sends
  users ||--o{ email_verifications : confirms
  users ||--o{ idempotency_keys : sends
  users ||--o{ workspace_members : joins
  workspaces ||--o{ workspace_members : has
  workspaces ||--o{ invitations : "invited to"
  workspaces ||--o{ documents : holds
  users ||--o{ documents : creates
  documents ||--o{ document_versions : has
  documents |o--o| document_versions : "current version"
  document_versions ||--o{ chunks : "split into"
  chunks ||--o{ chunk_embeddings : "embedded as"

  tenants {
    uuid id PK
    citext slug UK
    text status
  }
  users {
    uuid id PK
    uuid tenant_id FK
    citext email
    text role
    uuid customer_id FK
  }
  customers {
    uuid id PK
    uuid tenant_id FK
    text external_ref
    text tier
  }
  documents {
    uuid id PK
    uuid workspace_id FK
    text category
    text visibility
    uuid current_version_id FK
    timestamptz deleted_at
  }
  document_versions {
    uuid id PK
    uuid document_id FK
    int version_no
    text status
    bytea sha256
  }
  chunks {
    uuid id PK
    uuid version_id FK
    text heading_path
    text content
    tsvector search
  }
  chunk_embeddings {
    uuid chunk_id FK
    text model
    vector embedding
  }
  platform_admins {
    uuid id PK
    citext email UK
  }
```

## 5.2 ER diagram: conversations, AI and support

```mermaid
erDiagram
  workspaces ||--o{ conversations : contains
  customers ||--o{ conversations : starts
  users |o--o{ conversations : handles
  conversations ||--o{ messages : has
  users |o--o{ messages : writes
  conversations ||--o{ feedback : receives
  messages |o--o{ feedback : receives
  conversations ||--o{ agent_turns : has
  messages ||--o{ agent_turns : "triggers or answers"
  agent_turns ||--o{ llm_calls : makes
  agent_turns ||--o{ tool_calls : makes
  messages ||--o{ message_sources : cites
  chunks |o--o{ message_sources : "quoted in"
  conversations ||--o{ escalations : has
  agent_turns |o--o{ escalations : raises
  users |o--o{ escalations : claims
  conversations ||--o{ approvals : has
  tool_calls |o--o{ approvals : requests
  users |o--o{ approvals : "requests or decides"
  conversations |o--o{ tickets : "linked to"
  workspaces ||--o{ tickets : has
  customers ||--o{ tickets : has
  users |o--o{ tickets : "assigned to"
  tickets ||--o{ ticket_events : has
  users |o--o{ ticket_events : performs
  conversations ||--o{ internal_notes : has
  users ||--o{ internal_notes : writes
  tenants ||--o{ audit_log : has
  tenants ||--o{ jobs : has

  conversations {
    uuid id PK
    text status
    uuid assigned_to FK
    text origin
    bigint last_seq
  }
  messages {
    uuid id PK
    bigint seq
    text author
    text content
    uuid client_key
  }
  agent_turns {
    uuid id PK
    uuid trigger_message_id FK
    text status
    text confidence
    uuid correlation_id
  }
  tool_calls {
    uuid id PK
    text tool_name
    text risk
    text permission_result
    text status
    text idempotency_key
  }
  approvals {
    uuid id PK
    text action
    text order_number
    bigint amount_minor
    text status
    uuid decided_by FK
  }
  escalations {
    uuid id PK
    text reason_code
    text priority
    text status
  }
  tickets {
    uuid id PK
    bigint number
    text status
    text priority
    text sync_status
  }
  audit_log {
    bigint id PK
    text actor_type
    text action
    text outcome
    uuid correlation_id
  }
  jobs {
    uuid id PK
    text kind
    text status
    timestamptz lease_until
  }
```

## 5.3 Tenant isolation in three layers

1. **Application.** Every repository method takes a tenant context. This gives correct errors and good query plans.
2. **Row-level security.** The application role sees only rows matching `app.tenant_id`, set with `SET LOCAL` at the start of each transaction. If it is missing, queries return nothing.
3. **Composite foreign keys.** `(tenant_id, customer_id)` must exist as a pair, so a row cannot point into another tenant. Row-level security alone does not guarantee this, because foreign-key checks bypass it.

`SET LOCAL` ends with the transaction. That matters with connection pools: a plain `SET` could carry one tenant's context into the next request.

**Platform administrators** use a separate login path and database role that can reach only `tenants` and `platform_admins`. That role is added with the platform endpoints in Phase 1.

## 5.4 Rules the database enforces itself

| Rule | How |
|---|---|
| No refund proceeds without a recorded human decision | `approvals_human_decision` check |
| Nobody approves their own request | `approvals_no_self_approval` check |
| One active refund per order | Partial unique index |
| One AI turn per customer message, one running turn per conversation | Unique constraint and partial unique index |
| One open ticket per conversation | Partial unique index |
| Every write tool has an idempotency key | Check on `tool_calls` |
| Audit records cannot be changed by the application | No `UPDATE` or `DELETE` privilege |
| Only customers link to a customer record | Check on `users` |
| A document's live version belongs to that document | Composite foreign key |
| Escalation to a human cannot be switched off | Check on `tenant_settings` |

A database owner can still alter the audit log. Shipping it to write-once storage would close that gap and is on the roadmap.

## 5.5 Vector search

- **384 dimensions** match the default model, `bge-small-en-v1.5`. A model with another size needs a new column and a re-index.
- An HNSW index searches first and filters by tenant afterwards, which can return too few results for a small tenant. pgvector's **iterative scan** (0.8 and later) keeps searching until enough rows match, so it will be enabled explicitly.
- For small tenants, filtering first and scanning exactly is simpler and has perfect recall. Phase 2 benchmarks both, and the retrieval module picks by tenant size.

## 5.6 Data lifecycle

| Data | Default retention | On expiry |
|---|---|---|
| Message text, summaries, tool arguments and results | 365 days (tenant setting) | Replaced with a placeholder. Rows stay so metrics and audit links remain valid. |
| Audit log | 2 years | Removed by a maintenance role, never by the application |
| Refresh tokens | 30 days after expiry | Deleted |
| Deleted documents | Hidden immediately | Chunks, embeddings and file purged by a job |
| Completed jobs | 14 days | Deleted |
| Idempotency keys | 24 hours | Deleted |

**Erasing a customer** replaces their name and email, sets `erased_at`, removes their login and redacts their messages. Ticket and refund records stay with the identity removed, because financial records usually must be kept. The legal position is for each tenant to confirm.

## 5.7 Migrations

- Alembic runs as the owner role in a one-off container before the application starts.
- Changes are additive first: add, backfill, switch, then remove in a later release.
- The SQL migrations are the only definition of the schema ([ADR-0010](../adr/0010-sql-first-data-access.md)). The tests apply all of them to an empty database and fail if a table with `tenant_id` lacks row-level security.
