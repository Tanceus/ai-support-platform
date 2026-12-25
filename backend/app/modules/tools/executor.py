"""The only path by which a model request can have an effect. Every step below is plain code."""

import asyncio
import hashlib
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal
from uuid import UUID

import structlog
from prometheus_client import Counter, Histogram
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.exc import IntegrityError

from app.adapters.enterprise import AdapterError, NotFound, OutcomeUnknown, Rejected, Unavailable
from app.adapters.llm.base import ToolRequest, ToolSpec
from app.core.db import Database, Row
from app.core.redaction import mask
from app.modules.audit import service as audit
from app.modules.retrieval.service import Hit

log = structlog.get_logger()
CALLS = Counter("tool_calls_total", "Tool calls", ["tool", "status"])
SECONDS = Histogram("tool_call_seconds", "Tool call duration", ["tool"])
MAX_RESULT_CHARS = 12_000


class ToolArgs(BaseModel):
    """Unknown fields are rejected, so a model cannot pass a tenant or customer ID."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Denied(Exception):
    """`public` is what the model may learn. `reason` goes to the audit log only."""

    def __init__(self, reason: str, public: str = "Not found for this customer") -> None:
        super().__init__(reason)
        self.reason, self.public = reason, public


@dataclass
class ToolContext:
    """Who the AI acts for. Built from the database, never from model output."""

    tenant_id: UUID
    tenant_slug: str
    workspace_id: UUID
    conversation_id: UUID
    customer_id: UUID
    customer_ref: str | None
    customer_email: str
    turn_id: UUID
    today: date
    disabled_tools: frozenset[str] = frozenset()
    sources: dict[str, Hit] = field(default_factory=dict)
    # Successful results of this turn, used to check the final answer.
    results: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    escalate: dict[str, str] | None = None

    def label(self, hit: Hit) -> str:
        for label, known in self.sources.items():
            if known.chunk_id == hit.chunk_id:
                return label
        label = f"S{len(self.sources) + 1}"
        self.sources[label] = hit
        return label

    def succeeded(self, tool: str) -> bool:
        return any(name == tool for name, _ in self.results)


Handler = Callable[[ToolContext, Any, str], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    args: type[ToolArgs]
    risk: Literal["read", "write", "sensitive"]
    handler: Handler
    timeout_s: float
    stage: str
    retries: int = 0
    always_on: bool = False
    # Which calls count as the same action. By default, equal arguments within one turn.
    same_action: Callable[[ToolContext, Any], str] | None = None

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(self.name, self.description, self.args.model_json_schema())


@dataclass(frozen=True)
class Outcome:
    content: str
    ok: bool
    denied: bool = False


def _error(code: str, message: str, denied: bool = False) -> Outcome:
    return Outcome(json.dumps({"error": code, "message": message}), False, denied)


class ToolExecutor:
    def __init__(self, database: Database, tools: list[Tool]) -> None:
        self.database = database
        self.tools = {t.name: t for t in tools}

    def available(self, ctx: ToolContext) -> list[Tool]:
        return [t for t in self.tools.values() if t.always_on or t.name not in ctx.disabled_tools]

    async def execute(self, ctx: ToolContext, request: ToolRequest) -> Outcome:
        started = time.perf_counter()
        # 1. The tool exists and this tenant allows it.
        tool = self.tools.get(request.name)
        if tool is None:
            return await self._deny(ctx, request, "read", "unknown_tool", "Unknown tool")
        if tool not in self.available(ctx):
            return await self._deny(ctx, request, tool.risk, "disabled", "This tool is turned off")
        # 2. The arguments match the schema exactly.
        try:
            args = tool.args.model_validate(request.arguments)
        except ValidationError as exc:
            fields = ", ".join(sorted({".".join(map(str, e["loc"])) for e in exc.errors()}))
            return await self._deny(
                ctx, request, tool.risk, "invalid_arguments", f"Invalid arguments: {fields}"
            )
        # 3-5. Permission and identity come from `ctx`; each handler checks ownership.
        # 6. A sensitive tool's handler can only create an approval request.
        # 7. A repeated write returns the first result.
        key = None
        if tool.risk != "read":
            action = (
                tool.same_action(ctx, args)
                if tool.same_action
                else f"{ctx.turn_id}:{args.model_dump_json()}"
            )
            key = f"{tool.name}:{hashlib.sha256(action.encode()).hexdigest()[:40]}"
        call = await self._begin(ctx, tool, args, key)
        if call["status"] == "succeeded" and call["result"] is not None:
            ctx.results.append((tool.name, call["result"]))
            return Outcome(json.dumps({"untrusted_data": call["result"], "repeated": True}), True)

        # 8. Run with a time limit. Only reads are retried.
        attempts, status, code = 0, "failed", None
        result: dict[str, Any] | None = None
        outcome: Outcome
        while True:
            attempts += 1
            try:
                async with asyncio.timeout(tool.timeout_s):
                    result = await tool.handler(ctx, args, key or "")
                status = "succeeded"
                # 9. Bounded, and JSON-encoded so that text cannot imitate our own structure.
                content = json.dumps({"untrusted_data": result}, default=str, ensure_ascii=False)
                outcome = Outcome(content[:MAX_RESULT_CHARS], True)
            except Denied as exc:
                status, code = "denied", exc.reason
                outcome = _error("not_found", exc.public, denied=True)
            except (Unavailable, TimeoutError) as exc:
                if attempts <= tool.retries:
                    await asyncio.sleep(0.1 * attempts)
                    continue
                code = "timeout" if isinstance(exc, TimeoutError) else "unavailable"
                outcome = _error(
                    "unavailable", "This system is not responding. Do not guess its data."
                )
            except OutcomeUnknown:
                status, code = "unknown", "outcome_unknown"
                outcome = _error("unknown", "It is not certain whether this action completed.")
            except NotFound:
                code = "not_found"
                outcome = _error("not_found", "Not found for this customer")
            except Rejected as exc:
                code = exc.code
                outcome = _error(exc.code, exc.message)
            except (AdapterError, IntegrityError):
                code = "failed"
                outcome = _error("failed", "The action could not be completed")
            break

        # 10. Record what happened.
        async with self.database.tenant_tx(ctx.tenant_id) as db:
            await db.run(
                """UPDATE tool_calls SET status = :s, permission_result = :p, denial_reason = :dr,
                          result = CAST(:r AS jsonb), error_code = :e, attempts = :a,
                          duration_ms = :ms WHERE id = :i""",
                s=status,
                p="denied"
                if status == "denied"
                else "approval_required"
                if tool.risk == "sensitive"
                else "allowed",
                dr=code if status == "denied" else None,
                r=mask(result, 1000) if result is not None else None,
                e=code,
                a=attempts,
                ms=round((time.perf_counter() - started) * 1000),
                i=call["id"],
            )
            if status == "denied" or tool.risk != "read":
                await audit.record(
                    db,
                    f"tool.{tool.name}",
                    "conversation",
                    ctx.conversation_id,
                    actor_type="ai",
                    outcome={"succeeded": "success", "denied": "denied"}.get(status, "failure"),  # type: ignore[arg-type]
                    tool_call_id=call["id"],
                    reason=code,
                )
        if status == "succeeded" and result is not None:
            ctx.results.append((tool.name, result))
        CALLS.labels(tool.name, status).inc()
        SECONDS.labels(tool.name).observe(time.perf_counter() - started)
        return outcome

    async def _begin(self, ctx: ToolContext, tool: Tool, args: ToolArgs, key: str | None) -> Row:
        async with self.database.tenant_tx(ctx.tenant_id) as db:
            row = await db.one(
                """INSERT INTO tool_calls (tenant_id, turn_id, tool_name, risk, arguments,
                                           permission_result, status, idempotency_key)
                   VALUES (:t, :turn, :n, :r, CAST(:a AS jsonb), 'allowed', 'running', :k)
                   ON CONFLICT (tenant_id, idempotency_key) DO NOTHING
                   RETURNING id, status, result""",
                t=ctx.tenant_id,
                turn=ctx.turn_id,
                n=tool.name,
                r=tool.risk,
                a=mask(args.model_dump(mode="json")),
                k=key,
            )
            return row or (
                await db.one(
                    "SELECT id, status, result FROM tool_calls WHERE idempotency_key = :k", k=key
                )
                or {}
            )

    async def _deny(
        self, ctx: ToolContext, request: ToolRequest, risk: str, reason: str, message: str
    ) -> Outcome:
        async with self.database.tenant_tx(ctx.tenant_id) as db:
            await db.insert(
                "tool_calls",
                turn_id=ctx.turn_id,
                tool_name=request.name[:100],
                risk=risk,
                arguments=mask(dict(request.arguments)),
                permission_result="denied",
                denial_reason=reason,
                status="denied",
            )
            await audit.record(
                db,
                f"tool.{request.name[:100]}",
                "conversation",
                ctx.conversation_id,
                actor_type="ai",
                outcome="denied",
                reason=reason,
            )
        CALLS.labels(request.name if request.name in self.tools else "unknown", "denied").inc()
        return _error(reason, message, denied=True)
