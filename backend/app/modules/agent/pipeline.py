"""One AI turn: from a customer message to a checked reply, or to a person."""

import asyncio
import json
import re
import time
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import structlog
from prometheus_client import Counter, Histogram
from pydantic import ValidationError

from app.adapters.llm.base import Completion, LLMError, LLMProvider, Message, Purpose, ToolResult
from app.adapters.llm.pricing import PRICE_TABLE_VERSION, estimate_cost
from app.core.config import Settings
from app.core.db import Database, Db, Row
from app.modules.agent import verification
from app.modules.agent.prompts import (
    AGENT_SYSTEM,
    PROMPT_VERSION,
    SUMMARY_SYSTEM,
    VERIFY_SYSTEM,
    AgentReply,
    Verdict,
    schema,
)
from app.modules.audit import service as audit
from app.modules.conversations import service as conversations
from app.modules.conversations.events import Events
from app.modules.escalation import rules
from app.modules.escalation import service as escalation
from app.modules.tools.executor import ToolContext, ToolExecutor
from app.worker import queue
from app.worker.queue import Job, JobDeferred

log = structlog.get_logger()
TURNS = Counter("agent_turns_total", "Finished AI turns", ["status", "reason"])
TURN_SECONDS = Histogram(
    "agent_turn_seconds", "AI turn duration", buckets=(0.1, 0.25, 0.5, 1, 2, 4, 8, 12, 20, 40, 60)
)
LLM_CALLS = Counter("llm_calls_total", "Model calls", ["purpose", "model", "result"])
LLM_TOKENS = Counter("llm_tokens_total", "Model tokens", ["model", "direction"])
LLM_SECONDS = Histogram(
    "llm_call_seconds", "Model call duration", ["purpose"], buckets=(0.1, 0.5, 1, 2, 4, 8, 15, 30)
)

MAX_MODEL_CALLS = 6
MAX_TOOL_CALLS = 8
HISTORY_MESSAGES = 16
SUMMARIZE_AFTER = 20
KEEP_AFTER_SUMMARY = 8
DENIED_LIMIT = 3
# One call for the reply and one to correct it, instead of searching until the limit.
LAST_CALLS = "You have no more tool calls. Reply to the customer now with what you have found."
_CONTEXT_TAG = re.compile(r"</?\s*context\s*>", re.IGNORECASE)


class Escalate(Exception):
    def __init__(self, reason: str, summary: str | None = None) -> None:
        super().__init__(reason)
        self.reason, self.summary = reason, summary


@dataclass
class Turn:
    ctx: ToolContext
    company: str
    question: str
    history: list[Message]
    signals: rules.Signals
    over_budget: bool
    notes: dict[str, Any] = field(default_factory=dict)
    verdict: dict[str, Any] = field(default_factory=dict)
    retried: bool = False


class TurnRunner:
    def __init__(
        self,
        database: Database,
        llm: LLMProvider,
        executor: ToolExecutor,
        events: Events,
        settings: Settings,
    ) -> None:
        self.database, self.llm, self.executor = database, llm, executor
        self.events, self.settings = events, settings

    # ------------------------------------------------------------------ job entry points
    async def run(self, job: Job) -> None:
        turn = await self._start(job)
        if turn is None:
            return
        started = time.perf_counter()
        ctx = turn.ctx
        try:
            async with asyncio.timeout(self.settings.turn_timeout_s):
                reply, cited = await self._answer(turn)
            status = await self._finish(turn, reply, cited)
            reason = ""
        except Escalate as exc:
            status, reason = await self._escalate(turn, exc.reason, exc.summary), exc.reason
        except TimeoutError:
            status = await self._escalate(turn, "repeated_failure", "The AI took too long")
            reason = "repeated_failure"
        except LLMError as exc:
            if exc.retryable:
                raise  # the queue tries again, and `dead` hands over if that fails too
            status = await self._escalate(turn, "repeated_failure", "The AI is not available")
            reason = "repeated_failure"
        TURNS.labels(status, reason).inc()
        TURN_SECONDS.observe(time.perf_counter() - started)
        await self.events.publish(ctx.tenant_id, ctx.conversation_id)

    async def dead(self, job: Job) -> None:
        """Every attempt failed. The customer still gets an answer: a person takes over."""
        turn_id = UUID(job.payload["turn_id"])
        async with self.database.tenant_tx(job.tenant_id) as db:
            row = await db.one(
                """UPDATE agent_turns SET status = 'failed', finished_at = now()
                   WHERE id = :t AND status IN ('queued', 'running') RETURNING conversation_id""",
                t=turn_id,
            )
            if row is None:
                return
            await escalation.escalate(
                db,
                row["conversation_id"],
                "repeated_failure",
                turn_id=turn_id,
                summary="The AI could not answer because of a technical problem",
                author="system",
            )
        TURNS.labels("failed", "repeated_failure").inc()
        await self.events.publish(job.tenant_id, row["conversation_id"])

    async def summarize(self, job: Job) -> None:
        """Replace older messages by a summary, so the model's input stays bounded."""
        conversation_id, turn_id = (UUID(job.payload[k]) for k in ("conversation_id", "turn_id"))
        async with self.database.tenant_tx(job.tenant_id) as db:
            conv = await db.one("SELECT * FROM conversations WHERE id = :c", c=conversation_id)
            if conv is None:
                return
            upto = conv["last_seq"] - KEEP_AFTER_SUMMARY
            rows = await db.all(
                """SELECT author, content FROM messages WHERE conversation_id = :c
                   AND seq > :a AND seq <= :b ORDER BY seq""",
                c=conversation_id,
                a=conv["summary_upto_seq"],
                b=upto,
            )
        if not rows:
            return
        text = "\n".join(
            ([f"Earlier summary: {conv['summary']}"] if conv["summary"] else [])
            + [f"{r['author'].title()}: {r['content'][:1500]}" for r in rows]
        )
        done = await self._call(
            job.tenant_id, turn_id, "summarize", SUMMARY_SYSTEM, [Message("user", text)]
        )
        if done.stop_reason != "end" or not done.text.strip():
            raise LLMError("no_summary", True)
        async with self.database.tenant_tx(job.tenant_id) as db:
            await db.run(
                """UPDATE conversations SET summary = :s, summary_upto_seq = :u
                   WHERE id = :c AND summary_upto_seq < :u""",
                s=done.text.strip()[:3000],
                u=upto,
                c=conversation_id,
            )

    # ------------------------------------------------------------------ steps
    async def _start(self, job: Job) -> Turn | None:
        turn_id = UUID(job.payload["turn_id"])
        async with self.database.tenant_tx(job.tenant_id) as db:
            row = await db.one(
                """SELECT a.id, a.status AS turn_status, m.seq, m.content, m.created_at AS asked_at,
                          c.id AS conversation_id, c.status, c.workspace_id, c.summary,
                          c.summary_upto_seq, cu.id AS customer_id, cu.external_ref, cu.email,
                          cu.tier, t.slug, t.name AS company, s.disabled_tools, s.daily_token_budget
                   FROM agent_turns a JOIN messages m ON m.id = a.trigger_message_id
                   JOIN conversations c ON c.id = a.conversation_id
                   JOIN customers cu ON cu.id = c.customer_id
                   JOIN tenants t ON t.id = a.tenant_id
                   JOIN tenant_settings s ON s.tenant_id = a.tenant_id
                   WHERE a.id = :t FOR UPDATE OF a, c""",
                t=turn_id,
            )
            if row is None or row["turn_status"] not in ("queued", "running"):
                return None
            conversation = row["conversation_id"]
            newer = await db.val(
                """SELECT EXISTS (SELECT 1 FROM messages WHERE conversation_id = :c
                                  AND author = 'customer' AND seq > :s)""",
                c=conversation,
                s=row["seq"],
            )
            if row["status"] != "ai_active" or newer:
                # A person has taken over, or a later message will be answered with this one.
                await self._close(db, turn_id, "discarded")
                return None
            if await db.val(
                """SELECT EXISTS (SELECT 1 FROM agent_turns WHERE conversation_id = :c
                                  AND status = 'running' AND id <> :t)""",
                c=conversation,
                t=turn_id,
            ):
                raise JobDeferred
            await db.run(
                """UPDATE agent_turns SET status = 'running', prompt_version = :p,
                          started_at = coalesce(started_at, now()) WHERE id = :t""",
                p=PROMPT_VERSION,
                t=turn_id,
            )
            recent = await db.all(
                """SELECT author, content, seq FROM messages WHERE conversation_id = :c
                   AND seq > :after AND author <> 'system' ORDER BY seq DESC LIMIT :n""",
                c=conversation,
                after=row["summary_upto_seq"],
                n=HISTORY_MESSAGES,
            )
            used = await db.val(
                """SELECT coalesce(sum(input_tokens + cached_input_tokens + output_tokens), 0)
                   FROM llm_calls WHERE created_at >= date_trunc('day', now())"""
            )
        recent.reverse()
        said = [r["content"] for r in recent if r["author"] == "customer"]
        ctx = ToolContext(
            tenant_id=job.tenant_id,
            tenant_slug=row["slug"],
            workspace_id=row["workspace_id"],
            conversation_id=conversation,
            customer_id=row["customer_id"],
            customer_ref=row["external_ref"],
            customer_email=row["email"],
            turn_id=turn_id,
            today=datetime.now(UTC).date(),
            disabled_tools=frozenset(row["disabled_tools"]),
        )
        return Turn(
            ctx=ctx,
            company=row["company"],
            question=row["content"],
            history=self._history(recent, row["summary"], ctx),
            signals=rules.Signals(
                row["content"], said[-2] if len(said) > 1 else None, row["tier"], row["email"]
            ),
            over_budget=used >= row["daily_token_budget"],
        )

    @staticmethod
    def _history(recent: list[Row], summary: str | None, ctx: ToolContext) -> list[Message]:
        history: list[Message] = []
        for r in recent:
            text = _CONTEXT_TAG.sub("", r["content"])[:4000]
            if r["author"] == "agent":
                text = f"(A member of our team wrote:) {text}"
            role: Any = "user" if r["author"] == "customer" else "assistant"
            if history and history[-1].role == role:
                history[-1] = Message(role, f"{history[-1].text}\n\n{text}")
            else:
                history.append(Message(role, text))
        while history and history[0].role != "user":
            history.pop(0)
        context = f"Today is {ctx.today:%A, %B} {ctx.today.day}, {ctx.today.year}."
        if summary:
            context += f"\nEarlier in this conversation: {summary}"
        last = history[-1]
        history[-1] = Message("user", f"<context>\n{context}\n</context>\n{last.text}")
        return history

    async def _status(self, turn: Turn, stage: str) -> None:
        await self.events.publish(
            turn.ctx.tenant_id, turn.ctx.conversation_id, "turn", stage=stage,
            turn_id=turn.ctx.turn_id,
        )  # fmt: skip

    async def _answer(self, turn: Turn) -> tuple[AgentReply, list[str]]:
        ctx = turn.ctx
        if reason := rules.before_turn(turn.signals):
            raise Escalate(reason)
        if turn.over_budget:
            raise Escalate("budget_exhausted", "The daily AI budget is used up")
        if rules.INJECTION.search(turn.question):
            turn.notes["possible_injection"] = True  # recorded for review; limits hold anyway
        if rules.names_another_person(turn.signals):
            async with self.database.tenant_tx(ctx.tenant_id) as db:
                await audit.record(
                    db, "access.other_person", "conversation", ctx.conversation_id,
                    actor_type="ai", outcome="denied", reason="customer named another account",
                )  # fmt: skip
        await self._status(turn, "thinking")
        system = AGENT_SYSTEM.format(company=turn.company)
        tools = [t.spec for t in self.executor.available(ctx)]
        messages = list(turn.history)
        tool_calls = 0
        for calls_left in reversed(range(MAX_MODEL_CALLS)):
            done = await self._call(
                ctx.tenant_id, ctx.turn_id, "agent", system, messages, tools, schema(AgentReply)
            )
            if done.stop_reason == "refused":
                raise Escalate("restricted_request", "The AI declined to answer")
            if done.stop_reason == "tool_use":
                tool_calls += len(done.tool_requests)
                if tool_calls > MAX_TOOL_CALLS:
                    break
                results = []
                for request in done.tool_requests:
                    if tool := self.executor.tools.get(request.name):
                        await self._status(turn, tool.stage)
                    outcome = await self.executor.execute(ctx, request)
                    results.append(
                        ToolResult(request.id, request.name, outcome.content, not outcome.ok)
                    )
                if ctx.escalate:
                    raise Escalate(ctx.escalate["reason"], ctx.escalate["summary"])
                await self._check_denials(ctx)
                messages += [
                    Message("assistant", done.text, raw=done.raw),
                    Message(
                        "user",
                        LAST_CALLS if calls_left <= 2 else "",
                        tool_results=tuple(results),
                    ),
                ]
                continue
            try:
                if done.stop_reason != "end":
                    raise ValueError(done.stop_reason)
                reply = AgentReply.model_validate_json(done.text)
            except (ValidationError, ValueError):
                continue  # cut off or malformed: ask again, within the call limit
            await self._status(turn, "verifying")
            checked = await self._verify(turn, reply)
            if not checked.problems:
                reply.text = checked.text
                return reply, checked.cited
            if turn.retried:
                raise Escalate("verification_failed", "The AI's answer did not pass its checks")
            turn.retried = True
            messages += [
                Message("assistant", done.text, raw=done.raw),
                Message(
                    "user",
                    "Your reply was not sent, because it failed these checks: "
                    + "; ".join(checked.problems)
                    + ". Write a corrected reply. If you have no evidence, use no_answer.",
                ),
            ]
        raise Escalate("repeated_failure", "The AI reached its limit of steps")

    async def _verify(self, turn: Turn, reply: AgentReply) -> verification.Check:
        ctx = turn.ctx
        checked = verification.check(reply.text, reply.kind, ctx, turn.question)
        turn.verdict = {"code_checks": checked.problems or "passed"}
        if checked.problems or reply.kind != "answer":
            return checked
        data = {
            "question": turn.question,
            "answer": checked.text,
            "sources": [
                {"id": n, "title": h.document_title, "section": h.heading, "text": h.content}
                for n, h in ctx.sources.items()
            ],
            "tool_results": [
                {"tool": n, "result": r} for n, r in ctx.results if n in verification.ACCOUNT_TOOLS
            ],
        }
        verdict: Verdict | None = None
        for _ in range(2):
            done = await self._call(
                ctx.tenant_id,
                ctx.turn_id,
                "verify",
                VERIFY_SYSTEM,
                [Message("user", json.dumps(data, ensure_ascii=False, default=str))],
                None,
                schema(Verdict),
            )
            if done.stop_reason == "end":
                with suppress(ValidationError):
                    verdict = Verdict.model_validate_json(done.text)
                    break
        if verdict is None:  # an unchecked answer is never sent
            raise Escalate("verification_failed", "The AI's answer could not be checked")
        turn.verdict["model_check"] = verdict.model_dump()
        if verdict.sources_conflict:
            titles = sorted({h.document_title for h in ctx.sources.values()})
            turn.notes["conflicting_documents"] = titles
            raise Escalate("conflicting_policy", f"Sources disagree: {', '.join(titles)}")
        if not verdict.supported:
            claims = "; ".join(verdict.unsupported_claims)[:500]
            checked.problems.append(f"Not supported by the evidence: {claims}")
        return checked

    async def _check_denials(self, ctx: ToolContext) -> None:
        async with self.database.tenant_tx(ctx.tenant_id) as db:
            denied = await db.val(
                """SELECT count(*) FROM tool_calls t JOIN agent_turns a ON a.id = t.turn_id
                   WHERE a.conversation_id = :c AND t.status = 'denied'
                     AND t.denial_reason IN ('not_owner', 'unknown_tool', 'disabled')""",
                c=ctx.conversation_id,
            )
        if denied >= DENIED_LIMIT:
            raise Escalate("restricted_request", "Several requests were denied")

    async def _call(
        self,
        tenant: UUID,
        turn_id: UUID,
        purpose: Purpose,
        system: str,
        messages: list[Message],
        tools: Any = None,
        output_schema: dict[str, Any] | None = None,
    ) -> Completion:
        started = time.perf_counter()
        done: Completion | None = None
        error: str | None = None
        try:
            done = await self.llm.generate(
                purpose, system, messages, tools=tools, output_schema=output_schema
            )
            return done
        except LLMError as exc:
            error = exc.code
            raise
        finally:
            model = done.model if done else self.llm.model_for(purpose)
            seconds = time.perf_counter() - started
            LLM_CALLS.labels(purpose, model, error or "ok").inc()
            LLM_SECONDS.labels(purpose).observe(seconds)
            if done or error:
                usage = done.usage if done else None
                values: dict[str, Any] = {}
                if done and usage:
                    LLM_TOKENS.labels(model, "input").inc(
                        usage.input_tokens + usage.cached_input_tokens + usage.cache_write_tokens
                    )
                    LLM_TOKENS.labels(model, "output").inc(usage.output_tokens)
                    values = {
                        "input_tokens": usage.input_tokens + usage.cache_write_tokens,
                        "cached_input_tokens": usage.cached_input_tokens,
                        "output_tokens": usage.output_tokens,
                        "estimated_cost_usd": estimate_cost(model, usage),
                        "price_table_version": PRICE_TABLE_VERSION,
                        "stop_reason": done.stop_reason,
                    }
                async with self.database.tenant_tx(tenant) as db:
                    await db.insert(
                        "llm_calls",
                        turn_id=turn_id,
                        purpose=purpose,
                        provider=self.llm.name,
                        model=model,
                        latency_ms=round(seconds * 1000),
                        error_code=error,
                        **values,
                    )

    @staticmethod
    async def _close(
        db: Db,
        turn_id: UUID,
        status: str,
        *,
        reply: UUID | None = None,
        confidence: str | None = None,
        signals: dict[str, Any] | None = None,
        verdict: dict[str, Any] | None = None,
    ) -> int:
        return await db.run(
            """UPDATE agent_turns SET status = :s, finished_at = now(), reply_message_id = :r,
                      confidence = :c, confidence_signals = CAST(:sig AS jsonb),
                      verification = CAST(:v AS jsonb)
               WHERE id = :t AND status IN ('queued', 'running')""",
            s=status,
            r=reply,
            c=confidence,
            sig=signals or {},
            v=verdict or {},
            t=turn_id,
        )

    async def _finish(self, turn: Turn, reply: AgentReply, cited: list[str]) -> str:
        ctx = turn.ctx
        band, signals = verification.confidence(ctx, cited, turn.retried)
        signals |= turn.notes
        async with self.database.tenant_tx(ctx.tenant_id) as db:
            conv = await db.one(
                "SELECT * FROM conversations WHERE id = :c FOR UPDATE", c=ctx.conversation_id
            )
            if conv is None or conv["status"] != "ai_active":
                await self._close(db, ctx.turn_id, "discarded")  # a person took over meanwhile
                return "discarded"
            if reply.kind == "no_answer":
                previous = await db.val(
                    """SELECT status FROM agent_turns WHERE conversation_id = :c AND id <> :t
                       AND status <> 'discarded' ORDER BY created_at DESC LIMIT 1""",
                    c=ctx.conversation_id,
                    t=ctx.turn_id,
                )
                if previous == "no_answer":
                    return await self._hand_over(db, turn, "insufficient_evidence", None)
            message = await conversations.append(db, ctx.conversation_id, "ai", reply.text)
            for label in cited:
                hit = ctx.sources[label]
                await db.insert(
                    "message_sources",
                    message_id=message["id"],
                    label=label,
                    chunk_id=hit.chunk_id,
                    document_title=hit.document_title,
                    version_no=hit.version_no,
                    excerpt=hit.content[:600],
                    rerank_score=hit.rerank_score,
                )
            status = "no_answer" if reply.kind == "no_answer" else "answered"
            changed = await self._close(
                db, ctx.turn_id, status, reply=message["id"],
                confidence=band if reply.kind == "answer" else None,
                signals=signals, verdict=turn.verdict,
            )  # fmt: skip
            if not changed:
                raise RuntimeError("turn was closed by another worker")  # rolls the reply back
            await audit.record(
                db, "ai.replied", "conversation", ctx.conversation_id, actor_type="ai",
                turn_id=ctx.turn_id, kind=reply.kind, sources=len(cited),
            )  # fmt: skip
            if message["seq"] - conv["summary_upto_seq"] > SUMMARIZE_AFTER:
                await queue.enqueue(
                    db, "summarize",
                    {"conversation_id": str(ctx.conversation_id), "turn_id": str(ctx.turn_id)},
                    dedupe_key=str(ctx.turn_id), priority=queue.BACKGROUND, max_attempts=2,
                )  # fmt: skip
        return status

    async def _escalate(self, turn: Turn, reason: str, summary: str | None) -> str:
        async with self.database.tenant_tx(turn.ctx.tenant_id) as db:
            return await self._hand_over(db, turn, reason, summary)

    async def _hand_over(self, db: Db, turn: Turn, reason: str, summary: str | None) -> str:
        ctx = turn.ctx
        message = await escalation.escalate(
            db, ctx.conversation_id, reason, turn_id=ctx.turn_id, summary=summary
        )
        status = "escalated" if message else "discarded"
        await self._close(
            db, ctx.turn_id, status, reply=message["id"] if message else None,
            signals=turn.notes, verdict=turn.verdict,
        )  # fmt: skip
        return status
