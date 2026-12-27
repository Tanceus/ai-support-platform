# 4. Component Responsibilities

## 4.1 Components

| Component | Responsible for | Explicitly not responsible for | Owns tables |
|---|---|---|---|
| **API layer** | HTTP, validation, permission declaration, error format, pagination | Business rules | `idempotency_keys` |
| **identity** | Login, tokens, sessions, users, roles, invitations | Which tenant data exists | `users`, `sessions`, `invitations`, `email_verifications`, `platform_admins` |
| **tenancy** | Tenants, workspaces, settings, database tenant context | User passwords | `tenants`, `workspaces`, `workspace_members`, `tenant_settings` |
| **conversations** | Messages, state machine, summaries, feedback, live events | Deciding what to answer | `customers`, `conversations`, `messages`, `feedback` |
| **knowledge** | Upload, extraction, chunking, embedding, versions, deletion | Ranking | `documents`, `document_versions`, `chunks`, `chunk_embeddings` |
| **retrieval** | Hybrid search, fusion, reranking, context assembly | Writing answers | – (reads knowledge through its interface) |
| **ai_orchestration** | Turn pipeline, prompts, agent loop, verification, confidence | Executing side effects | `agent_turns`, `llm_calls`, `message_sources` |
| **tools** | Registry, authorization, validation, idempotency, execution, recording | Deciding *when* a tool is useful | `tool_calls` |
| **escalation** | Rules, queue, claim and handoff, approvals | Ticket fields | `escalations`, `approvals` |
| **ticketing** | Ticket lifecycle, notes, outbound sync | Conversation state | `tickets`, `ticket_events`, `internal_notes` |
| **adapters** | Translating to external systems; timeouts, retries, circuit breaker | Permissions | – |
| **analytics** | Metric definitions and queries | Changing data | – (read-only) |
| **audit** | Append-only record of security and business actions | Debug logging | `audit_log` |
| **worker** | Claiming jobs, leases, retries, dead-letter state | Business rules | `jobs` |

## 4.2 Tool executor

Every tool call passes these steps in this order. A failure at any step is recorded and returned to the model as a structured error.

1. **Exists and is enabled** for this tenant and caller type.
2. **Schema check.** Unknown or malformed arguments are rejected.
3. **Permission check** for the acting principal.
4. **Identity binding.** Tenant and customer IDs are injected from the session. If the model tries to supply them, step 2 already rejected the call.
5. **Ownership check.** For example, the order must belong to this customer. "Not yours" and "doesn't exist" return the same message.
6. **Risk gate.** Sensitive tools stop here and create an approval.
7. **Idempotency check.** A repeated write returns the first result.
8. **Execute** with timeout, retry policy and circuit breaker.
9. **Clean the result.** Drop unneeded fields, cap the size, mark it as untrusted data.
10. **Record** the call and its audit entry.

## 4.3 Tool catalogue

`R` = read, `W` = low-risk write, `S` = sensitive, needs approval.

| Tool | Risk | Model-supplied arguments | Timeout | Retry | Checks and limits |
|---|---|---|---|---|---|
| `search_knowledge_base` | R | `query`, `category?` | 5 s | 1 | Public documents only for customers |
| `retrieve_refund_policy` | R | `query?` | 5 s | 1 | Same search, fixed to the refund category |
| `get_customer_profile` | R | – | 3 s | 2 | Own profile only; returns first name, tier and masked contact |
| `get_order_status` | R | `order_number?` | 3 s | 2 | Own orders only; without a number, returns the latest 5 |
| `check_subscription` | R | – | 3 s | 2 | Own subscription only |
| `create_support_ticket` | W | `subject`, `description`, `category`, `priority` | 3 s | Safe by key | One open ticket per conversation; the model cannot set `urgent` |
| `update_support_ticket` | W | `comment` | 3 s | Safe by key | Only the ticket linked to this conversation; comment only |
| `send_customer_notification` | W | `template`, `variables` | 5 s | Safe by key | Fixed templates; only to the contact on file; max 3 per conversation |
| `escalate_to_human` | W | `reason`, `summary` | 3 s | Safe by key | Always permitted; cannot be disabled |
| `initiate_refund_request` | **S** | `order_number`, `item_ids`, `reason` | 5 s | Safe by key | Creates an approval only. The **amount is calculated by code** from the order, never by the model |

Reads that fail with a client error are not retried. Notifications are simulated in v1 and are labelled as simulated in the interface.

## 4.4 Escalation rules

Rules are ordinary code, evaluated before, during and after the agent loop.

| Code | Trigger | When | Priority |
|---|---|---|---|
| `customer_requested` | Customer asks for a person (phrase match, or the model calls the tool) | Before / during | Normal |
| `safety_or_legal` | Injury, legal threat, regulator, or self-harm wording. A product that failed dangerously, even without an injury | Before, or by the AI | Urgent |
| `high_priority_complaint` | Formal complaint, abuse by staff, or three or more unanswered messages. Angry words from a priority-tier customer, or twice in a row | Before, or by the AI | High |
| `insufficient_evidence` | Two no-answer turns in a row | After | Normal |
| `verification_failed` | Answer fails verification twice | After | Normal |
| `conflicting_policy` | Sources disagree | After | High |
| `approval_required` | Sensitive action requested | During | Normal |
| `restricted_request` | Three denied tool calls in one conversation | During | High |
| `repeated_failure` | Turn limits reached or a required system is unavailable | During | Normal |
| `budget_exhausted` | Tenant's daily AI budget is used up | Before | Normal |

`approval_required` creates a request in the approval queue and no handover, so the AI keeps answering other questions. All other codes hand the conversation to a person.

A phrase match can miss an unusual request for a person, so the model's own tool call is the second route. The evaluation set measures both.

## 4.5 State machines

```mermaid
stateDiagram-v2
  direction LR
  state "Conversation" as C {
    [*] --> ai_active
    ai_active --> waiting_for_human: escalate
    waiting_for_human --> human_active: agent claims
    human_active --> waiting_for_human: agent releases
    human_active --> ai_active: returned to AI
    ai_active --> resolved
    human_active --> resolved
    resolved --> ai_active: customer replies within 72 h
    resolved --> closed: after 72 h
    closed --> [*]
  }
```

```mermaid
stateDiagram-v2
  direction LR
  state "Approval" as A {
    [*] --> pending
    pending --> approved: approver accepts
    pending --> rejected: approver declines
    pending --> expired: 72 h
    approved --> executing: worker re-checks order
    executing --> executed
    executing --> failed: refused or invalid
    failed --> executing: manual retry
  }
```

```mermaid
stateDiagram-v2
  direction LR
  state "Ticket" as T {
    [*] --> open
    open --> in_progress
    in_progress --> pending_customer
    pending_customer --> in_progress
    open --> resolved
    in_progress --> resolved
    pending_customer --> resolved
    resolved --> in_progress: reopened
    resolved --> closed
    closed --> [*]
  }
```

## 4.6 Roles and permissions

| Permission | Customer | Agent | Manager | Admin |
|---|:-:|:-:|:-:|:-:|
| Chat; see own conversations and tickets | ✓ | – | – | – |
| View and answer workspace conversations | – | ✓ | ✓ | ✓ |
| Manage tickets and notes | – | ✓ | ✓ | ✓ |
| Read and search knowledge, including internal | – | ✓ | ✓ | ✓ |
| Approve refunds up to the agent limit (default 50.00) | – | ✓ | ✓ | – |
| Approve any refund | – | – | ✓ | – |
| Reassign others' work; view analytics | – | – | ✓ | ✓ |
| Manage knowledge documents | – | – | ✓ | ✓ |
| Manage users, workspaces, settings and tools | – | – | – | ✓ |
| View the audit log | – | – | – | ✓ |

- Administrators cannot approve refunds. The person who changes the limits should not also approve the money.
- Nobody can approve a request they raised themselves.
- **Platform administrators** are separate accounts that can list tenants, suspend them and view health. They hold none of the permissions above.

## 4.7 Main interfaces

These are the contracts that Phases 1–4 implement.

| Interface | Operations | Implementations in v1 |
|---|---|---|
| `LLMProvider` | `generate(messages, tools, output_schema, limits)` → text, tool requests, usage, stop reason | Claude, deterministic mock |
| `EmbeddingModel` | `embed(texts)`, `name`, `dimensions` | Sentence Transformers, deterministic hash (tests) |
| `Reranker` | `score(query, passages)` | Cross-encoder, pass-through (tests) |
| `CRMAdapter` | `find_customer`, `get_profile`, `get_subscription` | Simulator |
| `OrderAdapter` | `get_order`, `list_orders`, `create_refund(idempotency_key)`, `get_refund(idempotency_key)` | Simulator |
| `TicketingAdapter` | `create`, `update`, `get` | Simulator |
| `ObjectStorage` | `put`, `get`, `delete` | S3-compatible |

Adapters raise one shared set of errors: `NotFound`, `Rejected`, `Unavailable` and `OutcomeUnknown`. The last one matters most: it marks a write that may or may not have happened, so the caller must check before retrying.
