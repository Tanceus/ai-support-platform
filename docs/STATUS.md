# Project status

Updated 2026-12-29. **Complete for a local demo and a technical review. Not deployed. Not ready for production.** A real model has answered 40 test questions, once. All other tests use a rule-based stand-in.

## Phases

| Phase | State |
|---|---|
| 0 to 6 Design, foundation, knowledge, AI, integrations, handover, analytics | Complete, with the gaps listed below |
| 7 Security and reliability | Complete. Two speed targets and one coverage target missed. |
| 8 Deployment | Complete locally, and CI passes on GitHub. Cloud deployment waits for an account. |

## Results

| Area | Result | Report |
|---|---|---|
| Tests | 307 backend tests (2026-12-28) and 13 frontend tests pass. 87% backend coverage, measured on 2026-12-25 | [Tests](test-report.md) |
| Evaluation with the stand-in | 72 of 90 held-out cases | [Evaluation](../evals/reports/rag.md) |
| Evaluation with a real model | 38 of 40 other questions by automatic checks, `gemini-3.5-flash-lite`, one run. The owner read all 40 replies and marked 38 right, after seeing the automatic result. 2 of 5 cases for a person were not handed over. The score belongs to commit `9a6e81f`, before the fix in the next row | [Evaluation](../evals/reports/own.md) |
| Handover fix, new cases with the real model | Held back and run once: 8 of 8 cases for a person were handed over, and 8 of 8 ordinary questions were not. AI-drafted by the AI that wrote the fix | [Cases](../evals/reports/handover-gemini.jsonl) |
| Load | 100 customers at once, no failed request | [Performance](performance-report.md) |
| Security | 27 threats: 24 tested (2 of them only with the stand-in), 2 partial, 1 only reviewed | [Security](security-report.md) |
| Backup | Restored and compared in 12 s | [Runbook](runbook.md) |

## Partial

- **Speed.** Search (0.65 s instead of 0.5 s) and staff pages (up to 0.99 s instead of 0.2 s) miss their targets for 95% of requests on a busy computer.
- **Coverage** of the most sensitive modules is 84% to 96% instead of 95%.
- **Uploads.** The parser has a time limit, but no memory limit or network block of its own.
- **Search filters.** Category works; a date filter (part of FR-B7) does not exist.
- **Accessibility.** No automatic check or screen reader test was done (NFR-9).
- **Scans.** Packages were scanned, container images were not. One finding is open: Pillow, without a fix so far.

## Not done

| What | Why |
|---|---|
| Evaluation with Claude, the default model for real use | Needs an Anthropic API key and a budget |
| Cloud deployment | Needs an account, a domain and a budget. The [guide](deployment.md) and server configuration are written but untested. |
| Automatic browser tests | The screens were checked by hand |

## Simulated by design

CRM, orders, tickets, refunds and all email. No real integration exists. Without an email provider, invitations and customer sign-up do not work in production.

## Deliverables

| # | Deliverable | Where |
|---|---|---|
| 1 | Source code | `backend`, `frontend`, `deploy` |
| 2, 3, 5 | Architecture, ER and sequence diagrams | [Architecture](phase-0/03-architecture.md), [database](phase-0/05-database.md), [sequences](phase-0/07-sequences.md) |
| 4 | API documentation | [Guide](phase-0/06-api.md), [openapi.json](openapi.json) |
| 6 | Threat model | [Threat model](phase-0/08-threat-model.md) |
| 7 to 9 | Test, evaluation and performance reports | See "Results" |
| 10 to 12 | Docker, CI/CD, monitoring | `compose.yaml`, `.github/workflows/ci.yml`, `deploy/prometheus`, `deploy/grafana` |
| 13, 14 | README, decision records | [README](../README.md), [decisions](phase-0/09-technology-decisions.md) |
| 15 | Demo scenarios and data | [Demo guide](demo.md), `demo` |
| 16 | Limits and roadmap | This page |

## Roadmap

1. Evaluate again on new questions written by people.
2. Add single sign-on, multi-factor sign-in and a malware scan. Commission an independent penetration test.
3. Connect the first real ticket or order system, and email.
4. Measure on a dedicated server, then decide on faster ranking and a second API process.
5. Add languages other than English, and scanned PDFs.
6. Deduct return labels automatically.

Accepted risks are in the [threat model](phase-0/08-threat-model.md#87-accepted-risks-for-v1).
