"""Metric definitions and queries. Reads other modules' tables and changes nothing.

Each metric says how its number came about:
- measured: counted from records of real conversations
- estimated: calculated from an assumption, such as a price table
- simulated: from sample conversations or from the simulated model
"""

from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID

from app.core.db import Db, Row
from app.modules.identity.service import Principal
from app.modules.tenancy.service import IN_SCOPE, scope


@dataclass(frozen=True)
class Period:
    since: date
    until: date  # inclusive
    workspace_id: UUID | None
    origin: str


# Conversations that started in the period, in workspaces that this person may see.
_CONV = f"""conv AS (
  SELECT c.* FROM conversations c
  WHERE c.origin = :origin AND c.created_at >= CAST(:since AS date)
    AND c.created_at < CAST(:until AS date) + 1
    AND (CAST(:workspace AS uuid) IS NULL OR c.workspace_id = :workspace)
    AND {IN_SCOPE.format(column="c.workspace_id")})"""  # noqa: S608


def _params(principal: Principal, p: Period) -> dict[str, Any]:
    return {
        "origin": p.origin,
        "since": p.since,
        "until": p.until,
        "workspace": p.workspace_id,
        **scope(principal),
    }


def _metric(
    p: Period, key: str, label: str, value: Any, unit: str, sample: int, kind: str = "measured",
    note: str = "",
) -> dict[str, Any]:  # fmt: skip
    return {
        "key": key,
        "label": label,
        "value": float(value) if value is not None else None,
        "unit": unit,
        "kind": kind if p.origin == "live" else "simulated",
        "sample_size": sample,
        "note": note,
    }


def _share(part: int, whole: int) -> float | None:
    """None, not zero, when there is nothing to divide by."""
    return part / whole if whole else None


async def operations(db: Db, principal: Principal, p: Period) -> dict[str, Any]:
    args = _params(principal, p)
    row = await db.one(
        f"""WITH {_CONV}, waits AS (
          SELECT e.*, extract(epoch FROM e.claimed_at - e.created_at) AS claim_s,
            extract(epoch FROM (SELECT min(m.created_at) FROM messages m
              WHERE m.conversation_id = e.conversation_id AND m.author = 'agent'
              AND m.created_at >= e.created_at) - e.created_at) AS reply_s
          FROM escalations e JOIN conv ON conv.id = e.conversation_id),
        ai AS (
          SELECT extract(epoch FROM r.created_at - q.created_at) AS s FROM agent_turns t
          JOIN conv ON conv.id = t.conversation_id JOIN messages q ON q.id = t.trigger_message_id
          JOIN messages r ON r.id = t.reply_message_id),
        tick AS (SELECT t.* FROM tickets t JOIN conv ON conv.id = t.conversation_id)
        SELECT (SELECT count(*) FROM conv) AS started,
          (SELECT count(*) FROM conv WHERE status IN ('resolved', 'closed')) AS ended,
          (SELECT count(*) FROM conv WHERE status = 'waiting_for_human') AS waiting,
          (SELECT count(*) FROM conv WHERE status = 'human_active') AS with_team,
          (SELECT count(*) FROM messages m JOIN conv ON conv.id = m.conversation_id
             WHERE m.author = 'customer') AS customer_messages,
          (SELECT count(*) FROM ai) AS ai_replies,
          (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY s) FROM ai) AS ai_p50,
          (SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY s) FROM ai) AS ai_p95,
          (SELECT count(claim_s) FROM waits) AS claims,
          (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY claim_s) FROM waits) AS claim_p50,
          (SELECT count(reply_s) FROM waits) AS replies,
          (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY reply_s) FROM waits) AS reply_p50,
          (SELECT count(*) FROM tick) AS tickets,
          (SELECT count(*) FROM tick WHERE status NOT IN ('resolved', 'closed')) AS tickets_open,
          (SELECT count(resolved_at) FROM tick) AS tickets_done,
          (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY
             extract(epoch FROM resolved_at - created_at)) FROM tick) AS ticket_p50""",  # noqa: S608
        **args,
    )
    assert row is not None  # noqa: S101
    n = row["started"]
    return {
        "metrics": [
            _metric(p, "conversations_started", "Conversations started", n, "count", n),
            _metric(p, "conversations_ended", "Conversations ended", row["ended"], "count", n),
            _metric(p, "waiting", "Waiting for a person now", row["waiting"], "count", n),
            _metric(p, "with_team", "With the team now", row["with_team"], "count", n),
            _metric(p, "customer_messages", "Customer messages", row["customer_messages"],
                    "count", n),
            _metric(p, "ai_response_p50", "AI response time, median", row["ai_p50"], "seconds",
                    row["ai_replies"]),
            _metric(p, "ai_response_p95", "AI response time, 95th percentile", row["ai_p95"],
                    "seconds", row["ai_replies"]),
            _metric(p, "queue_wait_p50", "Wait until taken over, median", row["claim_p50"],
                    "seconds", row["claims"]),
            _metric(p, "human_response_p50", "Wait for a human reply, median", row["reply_p50"],
                    "seconds", row["replies"]),
            _metric(p, "tickets_created", "Tickets created", row["tickets"], "count",
                    row["tickets"]),
            _metric(p, "tickets_open", "Tickets still open", row["tickets_open"], "count",
                    row["tickets"]),
            _metric(p, "ticket_resolution_p50", "Ticket resolution time, median",
                    row["ticket_p50"], "seconds", row["tickets_done"]),
        ],
        "daily": await _daily(db, args),
        "reasons": await db.all(
            f"""WITH {_CONV} SELECT e.reason_code AS name, count(*) AS count
                FROM escalations e JOIN conv ON conv.id = e.conversation_id
                GROUP BY 1 ORDER BY 2 DESC""",  # noqa: S608
            **args,
        ),
        "workload": await db.all(
            f"""WITH {_CONV} SELECT u.display_name AS name,
                  count(*) FILTER (WHERE conv.status = 'human_active') AS active,
                  count(*) FILTER (WHERE conv.status = 'resolved') AS resolved
                FROM conv JOIN users u ON u.id = conv.assigned_to
                GROUP BY u.id, 1 ORDER BY 2 DESC, 3 DESC LIMIT 50""",  # noqa: S608
            **args,
        ),
    }  # fmt: skip


async def _daily(db: Db, args: dict[str, Any]) -> list[Row]:
    return await db.all(
        f"""WITH {_CONV}
            SELECT CAST(d AS date) AS day, count(conv.id) AS started,
              count(conv.id) FILTER (WHERE EXISTS (SELECT 1 FROM escalations e
                WHERE e.conversation_id = conv.id)) AS escalated
            FROM generate_series(CAST(:since AS date), CAST(:until AS date), interval '1 day') d
            LEFT JOIN conv ON CAST(conv.created_at AS date) = CAST(d AS date)
            GROUP BY 1 ORDER BY 1""",  # noqa: S608
        **args,
    )


async def ai(db: Db, principal: Principal, p: Period) -> dict[str, Any]:
    args = _params(principal, p)
    row = await db.one(
        f"""WITH {_CONV}, turns AS (
          SELECT t.* FROM agent_turns t JOIN conv ON conv.id = t.conversation_id
          WHERE t.status NOT IN ('queued', 'running', 'discarded')),
        checked AS (SELECT * FROM turns WHERE verification ? 'model_check'),
        calls AS (SELECT c.* FROM tool_calls c JOIN turns ON turns.id = c.turn_id),
        llm AS (SELECT l.* FROM llm_calls l JOIN agent_turns t ON t.id = l.turn_id
                JOIN conv ON conv.id = t.conversation_id)
        SELECT (SELECT count(*) FROM turns) AS turns,
          (SELECT count(*) FROM turns WHERE status = 'answered') AS answered,
          (SELECT count(*) FROM turns WHERE status = 'no_answer') AS no_answer,
          (SELECT count(*) FROM turns WHERE status = 'escalated') AS escalated,
          (SELECT count(*) FROM checked) AS checked,
          (SELECT count(*) FROM checked WHERE status = 'answered') AS passed,
          (SELECT count(*) FROM calls WHERE status <> 'denied') AS permitted,
          (SELECT count(*) FROM calls WHERE status = 'succeeded') AS succeeded,
          (SELECT count(*) FROM calls WHERE status = 'denied') AS denied,
          (SELECT count(*) FROM llm) AS model_calls,
          (SELECT count(*) FROM llm WHERE error_code IS NOT NULL) AS model_errors,
          (SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) FROM llm) AS model_p95,
          (SELECT coalesce(sum(input_tokens + cached_input_tokens + output_tokens), 0)
             FROM llm) AS tokens,
          (SELECT coalesce(array_agg(DISTINCT provider), '{{}}') FROM llm) AS providers""",  # noqa: S608
        **args,
    )
    assert row is not None  # noqa: S101
    turns = row["turns"]
    mock = "mock" in row["providers"]
    # With the simulated model these numbers say nothing about a real model.
    kind = "simulated" if mock else "measured"
    return {
        "simulated_model": mock,
        "metrics": [
            _metric(p, "ai_turns", "AI turns", turns, "count", turns),
            _metric(p, "answer_rate", "Answered", _share(row["answered"], turns), "ratio", turns,
                    kind),
            _metric(p, "no_answer_rate", "No confirmed answer", _share(row["no_answer"], turns),
                    "ratio", turns, kind),
            _metric(p, "turn_escalation_rate", "Handed over", _share(row["escalated"], turns),
                    "ratio", turns, kind),
            _metric(p, "groundedness", "Answers that passed verification",
                    _share(row["passed"], row["checked"]), "ratio", row["checked"],
                    "simulated" if mock else "estimated",
                    "An automatic check, which can be wrong. See the evaluation for accuracy."),
            _metric(p, "tool_success_rate", "Tool calls that succeeded",
                    _share(row["succeeded"], row["permitted"]), "ratio", row["permitted"]),
            _metric(p, "tool_denied", "Tool calls denied", row["denied"], "count",
                    row["permitted"] + row["denied"]),
            _metric(p, "model_error_rate", "Model calls that failed",
                    _share(row["model_errors"], row["model_calls"]), "ratio", row["model_calls"],
                    kind),
            _metric(p, "model_latency_p95", "Model call time, 95th percentile",
                    row["model_p95"] / 1000 if row["model_p95"] is not None else None, "seconds",
                    row["model_calls"], kind),
            _metric(p, "tokens", "Tokens", row["tokens"], "count", row["model_calls"], kind),
        ],
        "tools": await db.all(
            f"""WITH {_CONV} SELECT c.tool_name AS name, count(*) AS calls,
                  count(*) FILTER (WHERE c.status = 'succeeded') AS succeeded,
                  count(*) FILTER (WHERE c.status IN ('failed', 'unknown')) AS failed,
                  count(*) FILTER (WHERE c.status = 'denied') AS denied,
                  percentile_cont(0.95) WITHIN GROUP (ORDER BY c.duration_ms) AS p95_ms
                FROM tool_calls c JOIN agent_turns t ON t.id = c.turn_id
                JOIN conv ON conv.id = t.conversation_id
                GROUP BY 1 ORDER BY 2 DESC LIMIT 30""",  # noqa: S608
            **args,
        ),
        "confidence": await db.all(
            f"""WITH {_CONV} SELECT t.confidence AS name, count(*) AS count
                FROM agent_turns t JOIN conv ON conv.id = t.conversation_id
                WHERE t.confidence IS NOT NULL GROUP BY 1 ORDER BY 2 DESC""",  # noqa: S608
            **args,
        ),
    }  # fmt: skip


async def business(db: Db, principal: Principal, p: Period) -> dict[str, Any]:
    args = _params(principal, p)
    row = await db.one(
        f"""WITH {_CONV}, facts AS (
          SELECT conv.id, conv.status, conv.reopened_count, conv.status IN ('resolved', 'closed') AS ended,
            EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id = conv.id
                    AND m.author = 'agent') AS human_message,
            EXISTS (SELECT 1 FROM approvals a WHERE a.conversation_id = conv.id
                    AND a.decided_by IS NOT NULL) AS human_decision,
            EXISTS (SELECT 1 FROM escalations e WHERE e.conversation_id = conv.id) AS escalated
          FROM conv),
        rates AS (SELECT f.rating FROM feedback f JOIN conv ON conv.id = f.conversation_id
                  WHERE f.message_id IS NULL AND f.rating IS NOT NULL),
        cost AS (SELECT l.*, t.conversation_id FROM llm_calls l
                 JOIN agent_turns t ON t.id = l.turn_id JOIN conv ON conv.id = t.conversation_id),
        refunds AS (SELECT a.* FROM approvals a JOIN conv ON conv.id = a.conversation_id
                    WHERE a.status = 'executed')
        SELECT count(*) AS started, count(*) FILTER (WHERE ended) AS ended,
          count(*) FILTER (WHERE status = 'resolved') AS resolved,
          count(*) FILTER (WHERE status = 'resolved' AND reopened_count = 0
            AND NOT human_message AND NOT human_decision) AS automated,
          count(*) FILTER (WHERE ended AND (human_message OR human_decision)) AS human,
          count(*) FILTER (WHERE escalated) AS escalated,
          (SELECT count(*) FROM rates) AS ratings,
          (SELECT count(*) FROM rates WHERE rating >= 4) AS satisfied,
          (SELECT sum(estimated_cost_usd) FROM cost) AS cost,
          (SELECT count(DISTINCT conversation_id) FROM cost
             WHERE estimated_cost_usd IS NOT NULL) AS priced,
          (SELECT max(price_table_version) FROM cost) AS prices,
          (SELECT count(*) FROM refunds) AS refunds,
          (SELECT coalesce(sum(amount_minor), 0) FROM refunds) AS refunded
        FROM facts""",  # noqa: S608
        **args,
    )
    assert row is not None  # noqa: S101
    ended, started = row["ended"], row["started"]
    cost = row["cost"] / row["priced"] if row["priced"] else None
    return {
        "metrics": [
            _metric(p, "resolution_rate", "Resolution rate", _share(row["resolved"], ended),
                    "ratio", ended, note="Resolved, out of conversations that have ended."),
            _metric(p, "automation_rate", "Automation rate", _share(row["automated"], ended),
                    "ratio", ended,
                    note="Resolved without any human message or decision, and never reopened."),
            _metric(p, "human_rate", "Human intervention rate", _share(row["human"], ended),
                    "ratio", ended),
            _metric(p, "escalation_rate", "Escalation rate", _share(row["escalated"], started),
                    "ratio", started, note="Out of all conversations that started."),
            _metric(p, "csat", "Customer satisfaction", _share(row["satisfied"], row["ratings"]),
                    "ratio", row["ratings"], note="Ratings of 4 or 5, out of all ratings."),
            _metric(p, "cost_per_conversation", "AI cost per conversation", cost, "usd",
                    row["priced"], "estimated",
                    f"Recorded tokens at the list prices of {row['prices']}." if row["prices"]
                    else "The simulated model has no price."),
            _metric(p, "refunds_issued", "Refunds issued", row["refunds"], "count",
                    row["refunds"]),
            _metric(p, "refund_total", "Refunds, total", row["refunded"] / 100, "usd",
                    row["refunds"], note="Issued in the simulated order system."),
        ],
        "daily": await _daily(db, args),
    }  # fmt: skip


REPORTS = {"operations": operations, "ai": ai, "business": business}
