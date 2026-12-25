# 6. API Endpoint Specification

This page explains the API. The exact fields are in [openapi.json](../openapi.json), which is exported from the code by `backend/scripts/export_openapi.py`; the script also lists differences from this page.

## 6.1 Conventions

| Topic | Rule |
|---|---|
| Base path | `/api/v1`. Breaking changes go to `/api/v2`. |
| Format | JSON, `snake_case`, UTC ISO 8601 times, money as `{ "amount_minor": 4999, "currency": "USD" }` |
| Authentication | `Authorization: Bearer <access token>`. The refresh token is an `HttpOnly`, `Secure`, `SameSite=Strict` cookie limited to `/api/v1/auth`. |
| Tenant | Taken from the token only. No endpoint accepts a tenant ID, except the platform endpoints. |
| Pagination | Cursor-based: `?limit=` (default 25, max 100) and `?cursor=`. Response: `{ "items": [], "next_cursor": null }` |
| Idempotency | `Idempotency-Key` header on writes marked **I** |
| Concurrent edits | `PATCH` on tickets requires `version`; a stale one returns 409 |
| Correlation | `X-Request-ID` is returned on every response |
| Not permitted to see it | 404, not 403, so that IDs cannot be probed |

**Errors** use one shape, based on RFC 9457:

```json
{
  "type": "about:blank",
  "title": "Approval already decided",
  "status": 409,
  "code": "approval_already_decided",
  "detail": "This request was approved at 14:02.",
  "request_id": "7f1c…",
  "errors": []
}
```

Common codes: 400 malformed, 401 not signed in, 403 role not permitted, 404, 409 conflict, 413 too large, 415 wrong file type, 422 validation, 429 rate limited (with `Retry-After`), 503 dependency unavailable.

**Roles below:** C customer, A agent, M manager, D company administrator, P platform administrator.

## 6.2 Authentication and account

| Method and path | Roles | Purpose |
|---|---|---|
| `POST /auth/register` | Public | Create organization, workspace and first administrator |
| `POST /auth/login` | Public | `{ tenant_slug, email, password }` → access token and refresh cookie |
| `POST /auth/refresh` | Cookie | Rotate the refresh token. Requires a matching `Origin`. |
| `POST /auth/logout` | Any | Revoke the current session |
| `POST /auth/customer-signup` | Public | Create a customer account. Linking it to an existing customer record requires email verification. |
| `POST /auth/verify-email` | Public | Confirm the emailed token |
| `POST /auth/accept-invite` | Public | Set a password from an invitation |
| `GET /me` | Any | Profile, role, permissions, workspaces |
| `GET /me/sessions` | Any | Active sessions |
| `DELETE /me/sessions/{id}` | Any | Revoke one |

Email delivery is simulated in v1: messages appear in a development outbox.

## 6.3 Organization administration

| Method and path | Roles | Purpose |
|---|---|---|
| `GET /organization` · `PATCH /organization` | D | Name and settings: refund limit, token budget, retention |
| `GET /organization/tools` | D | Tool list with status |
| `PATCH /organization/tools/{name}` | D | Enable or disable a tool |
| `GET /workspaces` · `POST /workspaces` | A M D · D | List own; create |
| `PATCH /workspaces/{id}` | D | Rename |
| `PUT /workspaces/{id}/members/{user_id}` · `DELETE` same path | D | Add or remove a member |
| `GET /users` · `PATCH /users/{id}` | D | List; change role or active state |
| `GET /invitations` · `POST /invitations` · `DELETE /invitations/{id}` | D | List, invite, withdraw |

## 6.4 Customer chat

| Method and path | Roles | Purpose |
|---|---|---|
| `POST /conversations` **I** | C | Start with a first message |
| `GET /conversations` | C A M D | Customers see their own. Staff filter by `status`, `customer_id`, `assigned_to`, `q`, dates. |
| `GET /conversations/{id}` | C A M D | Details. Staff also receive summary, assignment and AI trace links. |
| `GET /conversations/{id}/messages?after_seq=` | C A M D | Ordered messages; also used to catch up after a reconnect |
| `POST /conversations/{id}/messages` | C A M D | Send. `client_key` makes a resend safe. Returns 202 when an AI turn is queued. |
| `GET /conversations/{id}/events` | C A M D | Live event stream |
| `POST /conversations/{id}/request-human` | C | Escalate at once |
| `POST /conversations/{id}/feedback` | C | Rate the conversation or one message |

**Example: send a message**

```http
POST /api/v1/conversations/3f…/messages
{ "content": "My order NW-1042 hasn't arrived", "client_key": "b1e0…" }

202 Accepted
{ "message": { "id": "9a…", "seq": 5, "author": "customer", "content": "…" },
  "turn": { "id": "c4…", "status": "queued" } }
```

**Live events** (Server-Sent Events, read with `fetch` so that the token stays in a header):

| Event | Data | Notes |
|---|---|---|
| `turn.status` | `{ turn_id, stage }` | `thinking`, `searching`, `checking_order`, `verifying`. Not stored. |
| `message.created` | Full message with sources | ID is `seq`, used to resume |
| `conversation.updated` | `{ status, assigned_to_name }` | Handoff, resolution |
| `turn.failed` | `{ turn_id, code }` | Always followed by an escalation |

Live events only prompt the client; `GET …/messages` is the truth. A lost event therefore never loses a message.

A **source** shown to a customer has `label`, `document_title` and `excerpt`. Document IDs and scores go to staff only.

## 6.5 Agent workspace

| Method and path | Roles | Purpose |
|---|---|---|
| `GET /team` | A M D | Active colleagues, to assign work to |
| `GET /escalations` | A M D | Queue; filter by `status`, `priority`, `reason_code`, `workspace_id` |
| `POST /escalations/{id}/claim` | A M D | Take it. 409 if someone else has. |
| `POST /conversations/{id}/release` | A M D | Return it to the queue |
| `POST /conversations/{id}/assign` | M D | Assign to a specific agent |
| `POST /conversations/{id}/return-to-ai` | A M D | Hand back to the AI |
| `POST /conversations/{id}/resolve` | A M D | Close with a resolution note |
| `GET /conversations/{id}/notes` · `POST` same path | A M D | Internal notes |
| `POST /conversations/{id}/finish` | C | The customer ends the conversation as solved |
| `GET /conversations/{id}/trace` | A M D | Turns, tool calls, sources, checks, confidence |
| `GET /customers/{id}/context` | A M D | CRM profile, recent orders, tickets. Each part reports its own availability. |

## 6.6 Tickets

| Method and path | Roles | Purpose |
|---|---|---|
| `GET /tickets` | C A M D | List and filter; customers see their own |
| `POST /tickets` **I** | A M D | Create |
| `GET /tickets/{id}` | C A M D | Details with history; customers get public fields only |
| `PATCH /tickets/{id}` | A M D | Status, priority, assignment; needs `version` |
| `POST /tickets/{id}/comments` | A M D | Add a comment |
| `POST /tickets/{id}/sync` | A M D | Retry a failed sync |

## 6.7 Approvals

| Method and path | Roles | Purpose |
|---|---|---|
| `GET /approvals` | A M | Queue with order, amount, reason and policy evidence |
| `GET /approvals/{id}` | A M | Details, with the order's **current** state |
| `POST /approvals` **I** | A M | Request a refund on a customer's behalf |
| `POST /approvals/{id}/approve` | A (within limit) M | Approve; runs in the background |
| `POST /approvals/{id}/reject` | A M | Reject; reason required |
| `POST /approvals/{id}/retry` | M | Retry a failed execution with the same idempotency key |

## 6.8 Knowledge base

| Method and path | Roles | Purpose |
|---|---|---|
| `GET /documents` | A M D | Filter by workspace, category, visibility, status |
| `POST /documents` **I** | M D | Multipart upload → 202 |
| `GET /documents/{id}` | A M D | Details and versions |
| `PATCH /documents/{id}` | M D | Title, category, visibility |
| `DELETE /documents/{id}` | M D | Remove from retrieval now; purge later |
| `POST /documents/{id}/versions` **I** | M D | Upload a new version |
| `POST /documents/{id}/reindex` | M D | Rebuild chunks and embeddings |
| `POST /workspaces/{id}/reindex` | D | Rebuild a whole workspace |
| `GET /documents/{id}/versions/{version_no}/content` | A M D | Download through the API, always as an attachment |
| `POST /knowledge/search` | A M D | Test a query; returns every score |

## 6.9 Analytics and audit

| Method and path | Roles | Purpose |
|---|---|---|
| `GET /analytics/operations` | M D | Volumes, times, workload |
| `GET /analytics/ai` | M D | Tool success, no-answer, escalation, verifier results |
| `GET /analytics/business` | M D | Resolution, CSAT, cost, automation |
| `GET /analytics/evaluations` | M D | Published offline evaluation report files; the same for every tenant |
| `GET /analytics/export?report=` | M D | CSV |
| `GET /audit` | D | Filter by actor, action, resource, dates, correlation ID |

The three dashboard endpoints take `from`, `to`, `workspace_id` and `origin` (default `live`). Every metric states its kind:

```json
{ "key": "cost_per_conversation", "value": 0.041, "unit": "USD",
  "kind": "estimated", "origin": ["seed"], "sample_size": 312,
  "note": "Recorded tokens × price table 2026-12" }
```

The values above only illustrate the format.

## 6.10 Platform and operations

| Method and path | Roles | Purpose |
|---|---|---|
| `POST /platform/auth/login` | Public | Separate login with a separate token audience |
| `GET /platform/tenants` | P | Names, status, counts; no content |
| `PATCH /platform/tenants/{id}` | P | Suspend or reactivate; audited in that tenant's log |
| `GET /platform/jobs` | P | Queue depth and dead jobs, IDs only |
| `GET /health` | Public | Process is running |
| `GET /ready` | Internal | 200 if the database is reachable. Also reports Redis, which the service can do without. |
| `GET /dev/outbox` | Development only | The simulated emails |
| `GET /metrics` | Internal | Prometheus; blocked at Nginx |

`/health`, `/ready` and `/metrics` sit outside `/api/v1`.

## 6.11 Rate limits

Starting values, adjustable by configuration:

| Scope | Limit |
|---|---|
| Login, per account and per IP address | 5 per minute and 20 per minute |
| Registration, signup, invitations, per IP address | 5 per hour |
| Customer messages, per customer | 10 per minute, 200 per day |
| Uploads, per tenant | 60 per hour |
| Other endpoints, per user | 300 per minute |
