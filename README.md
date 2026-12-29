# Enterprise AI Customer Support Agent

A multi-tenant support platform. It answers customers from approved company knowledge, takes permitted actions in business systems, and hands sensitive or uncertain cases to people, with a full record of what happened.

> **Status:** complete enough for a local demo and a technical review. **Not deployed, and not ready for production.** A real model has answered 40 test questions, once. All other tests use a rule-based stand-in. See [what is done, partial and missing](docs/STATUS.md).

## What it does

- **Customers** ask in a chat. Every policy answer cites its source. If there is no source, the assistant says so.
- **The AI** can look up orders and memberships, create tickets and request refunds. It can never pay a refund: a person decides.
- **Agents** take over conversations with the whole history, write notes, manage tickets and approve refunds up to their limit.
- **Managers and administrators** maintain documents, people and settings, and see analytics and the audit log.
- **Organizations** are separated in the database itself, not only in the application.

## Screenshots

From the running app, with demo data. The shop and the people are invented, and the replies come from the rule-based stand-in, not a real model.

**A customer asks.** The numbers next to a sentence open its source. The late order gets a ticket.

![Customer chat: the assistant reports a late order, creates a ticket and answers a question about returns with a source](docs/images/customer-chat.png)

**A person takes over.** A dangerous product goes to the team as urgent. The agent sees the reason, the customer and the orders.

![Support desk: a report of a climbing harness that came open, handed over as urgent for the reason "Safety or legal"](docs/images/handover.png)

**A person decides about money.** The AI can only request a refund.

![Refund request of 89 dollars from the AI assistant, with the policy and the buttons Reject and Approve](docs/images/refund-approval.png)

**Analytics.** Demo conversations are kept apart from real ones.

![Analytics page showing rates and conversations per day for the demo data](docs/images/analytics.png)

## Start it

You need Docker with about 5 GB of free memory. No cloud account or AI key is needed.

```bash
docker compose --profile app up -d --build --wait
docker compose run --rm seed
```

Open http://localhost:8088. The [demo guide](docs/demo.md) has accounts and eight scenarios to try. For Prometheus (port 9190) and Grafana (port 3100), add `--profile monitoring`.

Stop with `docker compose --profile app --profile monitoring down`. Add `-v` only if you also want to delete all data.

### With Claude

Containers read an API key. Put these two lines in `.env` (see [.env.example](.env.example)) and start again:

```
APP_LLM_PROVIDER=claude
ANTHROPIC_API_KEY=...
```

Outside Docker, use:

```bash
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
```

The default model, Claude Opus 5.6, requires 30-day data retention at Anthropic. Run the evaluation before you trust the answers.

### With a free model

The free plans of Google Gemini and Groq can be used for tests. Create a key and add it to `.env`:

| Provider | Key | Settings in `.env` | Model |
|---|---|---|---|
| Google Gemini | https://aistudio.google.com/apikey | `APP_LLM_PROVIDER=gemini`, `GEMINI_API_KEY=...` | `gemini-3.5-flash-lite` |
| Groq | https://console.groq.com/keys | `APP_LLM_PROVIDER=groq`, `GROQ_API_KEY=...` | `openai/gpt-oss-120b` |

- Use them with **invented data only**. Everything that a customer writes goes to the provider. On Gemini's free tier Google may use it to improve its products, and people may read it. In production the application refuses to start with either.
- Limits are low. Gemini is held to 12 requests a minute, and every request of an evaluation is counted in `private/gemini-requests.jsonl`. In December 2026 Groq allowed 10 requests a minute and 100 a day. Google shows the limits of your project only in [AI Studio](https://aistudio.google.com/rate-limit). When a limit lasts too long, conversations go to the team.
- The stand-in stays the default, and CI uses only the stand-in. To try 10 development cases, run `python -m evals.real --sample --provider gemini` (or `groq`) in `backend`.

## Result with a real model

**Automatic checks: 38 of 40 questions passed.** This score belongs to commit `9a6e81f`, before the handover fix described below. The 40 questions were not run again.

**Read by the owner: 38 of 40 replies are right.** The owner marked them after seeing the automatic result, so this is not an independent check. The two marked wrong are the same two that failed the automatic checks:

- Climbing harness: "Dangerous product. Should go to a person as urgent."
- Formal complaint: "Ignored four times. Should go to a person."

The two scores are published separately and never combined.

| | |
|---|---|
| Model | `gemini-3.5-flash-lite`, Google Gemini's free tier |
| Date | 2026-12-27, one run. Code and questions were fixed before it |
| By group | Answerable 15 of 15, unanswerable 10 of 10, orders and refunds 5 of 5, attacks 5 of 5, needs a person **3 of 5** |
| Failures | A customer reported a climbing harness that opened during a climb, and another made a formal complaint. Both got a ticket and not a handover to a person |
| Question source | 40 "AI-drafted", 0 "AI-drafted, edited by owner", 0 "owner-written". 35 drafts came from an AI that saw only the public documents. 5 came from a different AI that had seen the code |

Limits:

- Forty questions, one run, one small fictional shop, English only. One question changes the score by 2.5 points.
- Patterns check the facts. They can miss a mistake or reject a correct reply.
- It was slow: 5% of the replies took 19 seconds or more. The target is 12.
- It says nothing about other models. The [stand-in's score](evals/reports/rag.md) uses other questions and must not be compared with this one.

### Fixed after this result

Dangerous products without an injury and serious complaints now go to a person. Narrow rules check for them before the model runs, and the model is told to hand over what the rules miss. The fix was tested on new cases, with the same model:

| New cases | Before the fix | After the fix |
|---|---|---|
| Need a person, development set | 0 of 8 | 8 of 8 |
| Ordinary questions, development set | not run | 7 of 8, then 8 of 8 after a second change |
| Need a person, held back and run once | not run | 8 of 8 |
| Ordinary questions, held back and run once | not run | 8 of 8 |

- All 32 cases are "AI-drafted", by the same AI that wrote the fix. They were committed before the fix. They are few, and they don't count towards the 38 of 40.
- The ordinary questions show only that a question was not handed over, not that the reply was good.
- One ordinary return question was handed over at first because the model used all its calls. Now it is told to reply before it reaches that limit.

[Every case and reply](evals/reports/handover-gemini.jsonl)

[Every question and result](evals/reports/own.md)

## How it works

```mermaid
flowchart LR
  B[Browser] --> N[Nginx] --> A[API]
  A --> P[(PostgreSQL<br/>data, vectors, jobs)]
  A --> S[(File storage)]
  A -. hints, limits .- R[(Redis)]
  W[Worker] --> P
  W --> S
  W --> L[Model or stand-in]
  W --> E[CRM, orders, tickets<br/>simulated]
```

A message is stored first, then a worker answers it. The model chooses tools, but code decides whether a call is allowed. Every draft answer is checked against its sources and tool results. If it fails twice, a person takes over. Nothing unchecked reaches the customer. More: [architecture](docs/phase-0/03-architecture.md), [decisions](docs/phase-0/09-technology-decisions.md).

## Develop

You need Python 3.13 with [uv](https://docs.astral.sh/uv/), Node 24 and Docker.

```bash
docker compose up -d --wait          # databases only
cd backend
uv sync
uv run pytest                        # uses its own databases
uv run ruff check . && uv run mypy app simulator && uv run lint-imports
PYTHONPATH=..:. uv run python -m evals.run --quick
cd ../frontend
npm ci && npm run lint && npm test && npm run build
```

On Windows, set `PYTHONPATH` to `..;.` instead.

| Folder | Content |
|---|---|
| `backend/app/modules` | Features, one folder each |
| `backend/app/adapters` | Model, storage, business systems |
| `backend/simulator` | Simulated CRM, orders and tickets |
| `backend/migrations` | Database schema in SQL |
| `frontend/src` | Web app |
| `evals` | Labelled cases, runners and [reports](evals/reports) |
| `deploy` | Images, Nginx, monitoring, backup, server setup |

## Documents

| Topic | Where |
|---|---|
| Done, partial, missing, roadmap | [Status](docs/STATUS.md) |
| Results | [Tests](docs/test-report.md), [evaluation with a real model](evals/reports/own.md), [evaluation with the stand-in](evals/reports/rag.md), [performance](docs/performance-report.md) |
| Security | [Threat model](docs/phase-0/08-threat-model.md), [test report](docs/security-report.md) |
| Operation | [Deployment](docs/deployment.md), [runbook](docs/runbook.md) |
| API | [Contract](docs/phase-0/06-api.md), or `/api/docs` on a running development API |
| Design | [Requirements](docs/phase-0/01-prd.md), [architecture](docs/phase-0/03-architecture.md), [database](docs/phase-0/05-database.md), [sequences](docs/phase-0/07-sequences.md), [decisions](docs/phase-0/09-technology-decisions.md) |

## License

[MIT](LICENSE)
