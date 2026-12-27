"""Any service that speaks the OpenAI chat completions format. Used for the free plans of
Groq and Google Gemini.

Such services often cannot use tools and a fixed JSON format in the same request. When both are
wanted, the final reply is one more tool, so the model must fill in the same fields. The pipeline
validates and checks that reply exactly like any other.
"""

import asyncio
import json
import random
import re
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
from pydantic import SecretStr

from app.adapters.llm.base import (
    Completion,
    LLMError,
    Message,
    Purpose,
    StopReason,
    ToolRequest,
    ToolSpec,
    Usage,
    strict_schema,
)

REPLY = "send_reply"
MAX_OUTPUT_TOKENS = 2000
DAY_IS_USED_UP_S = 3600.0
MINUTE_S = 61.0  # a second more than a minute, because the clocks differ
TRIES = 3
_STOP: dict[str, StopReason] = {
    "stop": "end",
    "tool_calls": "tool_use",
    "length": "max_tokens",
    "content_filter": "refused",
}
# The service noticed itself that the model wrote an invalid tool call or invalid JSON.
_INVALID = {"tool_use_failed", "json_validate_failed"}
# Google's documented placeholder for a tool call without the signature of the original reply.
_NO_SIGNATURE = {"google": {"thought_signature": "skip_thought_signature_validator"}}


@dataclass
class Limits:
    """What the service said about its limits, and how much waiting they caused."""

    requests: int = 0
    waited_s: float = 0
    requests_left_today: int | None = None
    # time.monotonic() at which it makes sense to try again
    retry_at: float = 0
    # time.time() of the requests of the last minute
    recent: deque[float] = field(default_factory=deque)

    def pause(self, per_minute: int) -> float:
        """Seconds until one more request keeps within the limit."""
        now = time.time()
        while self.recent and self.recent[0] <= now - MINUTE_S:
            self.recent.popleft()
        if len(self.recent) < per_minute:
            return 0
        return self.recent[-per_minute] + MINUTE_S - now


def seconds(value: str | None) -> float | None:
    """Reads "7", "7.66s", "2m59.56s" and "120ms"."""
    if not value:
        return None
    if re.fullmatch(r"\d+(\.\d+)?", value):
        return float(value)
    parts = re.findall(r"(\d+(?:\.\d+)?)(ms|h|m|s)", value)
    size = {"h": 3600, "m": 60, "s": 1, "ms": 0.001}
    return sum(float(n) * size[unit] for n, unit in parts) if parts else None


def _error(body: Any) -> dict[str, Any]:
    """Groq sends {"error": {...}}. Gemini can send the same inside a list."""
    if isinstance(body, list) and body:
        body = body[0]
    error = body.get("error") if isinstance(body, dict) else None
    return error if isinstance(error, dict) else {}


def _wait(header: str | None, error: dict[str, Any]) -> tuple[float, bool]:
    """Seconds to wait after a 429, and whether the limit of the day is used up."""
    listed = error.get("details")
    details = [d for d in listed if isinstance(d, dict)] if isinstance(listed, list) else []
    quotas = [
        str(v.get("quotaId"))
        for d in details
        for v in (d.get("violations") or [])
        if isinstance(v, dict)
    ]
    if error.get("code") == "quota_exceeded" or any("PerDay" in q for q in quotas):
        return DAY_IS_USED_UP_S, True
    named = [header, *(str(d["retryDelay"]) for d in details if d.get("retryDelay"))]
    waits = [s for s in map(seconds, named) if s is not None]
    return (max(waits) if waits else 5.0), False


async def _short_break(attempt: int) -> None:
    await asyncio.sleep(2 ** (attempt - 1) + random.random())  # noqa: S311


class OpenAICompatibleProvider:
    def __init__(
        self,
        name: str,
        base_url: str,
        api_key: SecretStr,
        model: str,
        *,
        effort: str,
        timeout_s: float,
        max_wait_s: float,
        max_output_tokens: int = MAX_OUTPUT_TOKENS,
        per_minute: int | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not api_key.get_secret_value():
            raise ValueError(f"The API key for {name} is not set.")
        self.name, self._model, self._effort = name, model, effort
        self._max_wait_s, self._max_output_tokens = max_wait_s, max_output_tokens
        self._per_minute, self._turn = per_minute, asyncio.Lock()
        self.limits = Limits()
        # The evaluation counts requests here and stops at its own limit.
        self.before_request: Callable[[], None] = lambda: None
        self.after_request: Callable[[str], None] = lambda outcome: None
        self._client = httpx.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {api_key.get_secret_value()}"},
            timeout=timeout_s,
            transport=transport,
            follow_redirects=False,
        )

    def model_for(self, purpose: Purpose) -> str:
        return self._model

    async def generate(
        self,
        purpose: Purpose,
        system: str,
        messages: list[Message],
        *,
        tools: list[ToolSpec] | None = None,
        output_schema: dict[str, Any] | None = None,
    ) -> Completion:
        request: dict[str, Any] = {
            "model": self._model,
            "max_completion_tokens": self._max_output_tokens,
            "reasoning_effort": self._effort,
            "messages": [{"role": "system", "content": system}, *_messages(messages)],
        }
        if tools:
            request["tools"] = [_tool(t.name, t.description, t.schema) for t in tools]
            if output_schema:
                about = "Send your reply to the customer. Use it when you need no other tool."
                request["tools"].append(_tool(REPLY, about, output_schema))
                request["tool_choice"] = "required"
        elif output_schema:
            request["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "result", "strict": True, "schema": strict_schema(output_schema),
                },
            }  # fmt: skip
        body = await self._post(request)
        if body is None:
            return Completion("", "invalid_output", self._model)
        return self._completion(body)

    async def _send(self, request: dict[str, Any]) -> httpx.Response:
        if self._per_minute:
            async with self._turn:
                while (wait := self.limits.pause(self._per_minute)) > 0:
                    self.limits.waited_s += wait
                    await asyncio.sleep(wait)
                self.before_request()
                self.limits.recent.append(time.time())
        else:
            self.before_request()
        self.limits.requests += 1
        outcome = "no_response"
        try:
            r = await self._client.post("/chat/completions", json=request)
            outcome = str(r.status_code)
            return r
        except httpx.HTTPError as exc:
            outcome = type(exc).__name__
            raise
        finally:
            self.after_request(outcome)

    async def _post(self, request: dict[str, Any]) -> dict[str, Any] | None:
        """None if the model's output was invalid. Errors carry a code and never any content."""
        for attempt in range(1, TRIES + 1):
            try:
                r = await self._send(request)
            except httpx.TimeoutException:
                raise LLMError("timeout", True) from None
            except httpx.HTTPError:
                if attempt < TRIES:
                    await _short_break(attempt)
                    continue
                raise LLMError("unreachable", True) from None
            left = r.headers.get("x-ratelimit-remaining-requests", "")
            if left.isdigit():
                self.limits.requests_left_today = int(left)
            try:
                body = r.json()
            except ValueError:
                body = None
            if r.status_code == 429:
                wait, day_is_used_up = _wait(r.headers.get("retry-after"), _error(body))
                if day_is_used_up:
                    self.limits.requests_left_today = 0
                self.limits.retry_at = time.monotonic() + wait
                if wait > self._max_wait_s or attempt == TRIES:
                    raise LLMError("rate_limited", True)
                self.limits.waited_s += wait
                await asyncio.sleep(wait)
                continue
            if r.status_code == 200 and isinstance(body, dict):
                return body
            if r.status_code == 200:
                raise LLMError("invalid_json", True)
            if _error(body).get("code") in _INVALID:
                return None
            if r.status_code >= 498 and attempt < TRIES:
                # Usually over in seconds. Without this, the whole turn would start again.
                await _short_break(attempt)
                continue
            raise LLMError(f"http_{r.status_code}", r.status_code >= 498)
        raise LLMError("rate_limited", True)

    def _completion(self, body: dict[str, Any]) -> Completion:
        try:
            choice = body["choices"][0]
            message = choice["message"]
            stop = _STOP.get(choice["finish_reason"], "invalid_output")
        except (KeyError, IndexError, TypeError):
            raise LLMError("invalid_json", True) from None
        counted = body.get("usage") or {}
        cached = (counted.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
        usage = Usage(
            input_tokens=max(0, (counted.get("prompt_tokens") or 0) - cached),
            cached_input_tokens=cached,
            output_tokens=counted.get("completion_tokens") or 0,
        )
        model = body.get("model") or self._model
        if message.get("refusal"):
            return Completion("", "refused", model, usage=usage)

        text = message.get("content") or ""
        if stop != "tool_use":
            # Tool calls in a reply that was cut off or ended otherwise never cause actions.
            raw = {"role": "assistant", "content": text}
            return Completion(text, stop, model, usage=usage, raw=raw)

        calls, reply = [], None
        for call in message.get("tool_calls") or []:
            try:
                name, arguments = call["function"]["name"], call["function"]["arguments"]
                parsed = json.loads(arguments or "{}")
                request = ToolRequest(str(call["id"]), str(name), parsed)
            except (KeyError, TypeError, ValueError):
                return Completion("", "invalid_output", model, usage=usage)
            if not isinstance(parsed, dict):
                return Completion("", "invalid_output", model, usage=usage)
            if name == REPLY:
                reply = (call, arguments)
            else:
                calls.append((call, request))
        if calls:
            # A reply written before the results are known is worthless, so it is dropped.
            kept = [c for c, _ in calls]
            if reply and reply[0].get("extra_content") and not kept[0].get("extra_content"):
                # Gemini signs only the first call, and that was the dropped reply.
                kept[0] = {**kept[0], "extra_content": _NO_SIGNATURE}
            raw = _assistant(text, kept)
            return Completion(text, "tool_use", model, tuple(r for _, r in calls), usage, raw)
        if reply:
            return Completion(reply[1], "end", model, usage=usage, raw=_assistant(text, [reply[0]]))
        return Completion("", "invalid_output", model, usage=usage)


def _tool(name: str, description: str, schema: dict[str, Any]) -> dict[str, Any]:
    function = {"name": name, "description": description, "parameters": strict_schema(schema)}
    return {"type": "function", "function": function}


def _assistant(text: str, calls: list[dict[str, Any]]) -> dict[str, Any]:
    kept = [
        {
            "id": c["id"], "type": "function",
            "function": {k: c["function"][k] for k in ("name", "arguments")},
            # Gemini refuses a tool call that comes back without its signature.
            **({"extra_content": c["extra_content"]} if c.get("extra_content") else {}),
        }
        for c in calls
    ]  # fmt: skip
    return {"role": "assistant", "content": text or None, "tool_calls": kept}


def _messages(messages: list[Message]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for m in messages:
        if m.raw is not None:
            out.append(m.raw)
            continue
        out += [
            {"role": "tool", "tool_call_id": r.id, "name": r.name, "content": r.content}
            for r in m.tool_results
        ]
        if not m.text and m.tool_results:
            continue
        # Our answer to a rejected reply must refer to the call that contained it.
        last = (out[-1].get("tool_calls") or [None])[0] if out else None
        if m.role == "user" and last and last["function"]["name"] == REPLY:
            out.append(
                {"role": "tool", "tool_call_id": last["id"], "name": REPLY, "content": m.text}
            )
        else:
            out.append({"role": m.role, "content": m.text})
    return out
