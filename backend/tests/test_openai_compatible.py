"""The OpenAI-compatible provider against a fake service. No key and no network needed."""

import json
from typing import Any

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from app.adapters.llm import openai_compatible as module
from app.adapters.llm.base import LLMError, Message, ToolResult, ToolSpec
from app.adapters.llm.openai_compatible import REPLY, OpenAICompatibleProvider, seconds
from app.container import build_llm
from app.core.config import Settings
from app.modules.agent.prompts import AgentReply, Verdict, schema

KEY = "test-key-never-real"
TOOL = ToolSpec(
    "get_order_status", "x", {"type": "object", "properties": {"n": {"type": "string"}}}
)


class Service:
    def __init__(self, *replies: Any) -> None:
        self.replies, self.sent = list(replies), []  # type: ignore[var-annotated]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == f"Bearer {KEY}"
        self.sent.append(json.loads(request.content))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, httpx.Response):
            return reply
        return httpx.Response(200, json=reply, headers={"x-ratelimit-remaining-requests": "77"})


def provider(*replies: Any) -> tuple[OpenAICompatibleProvider, Service]:
    service = Service(*replies)
    return OpenAICompatibleProvider(
        "groq", "https://llm.test/v1", SecretStr(KEY), "m-1",
        effort="medium", timeout_s=5, max_wait_s=20, transport=httpx.MockTransport(service),
    ), service  # fmt: skip


def said(
    finish: str, content: str | None = None, *calls: tuple[str, str], **extra: Any
) -> dict[str, Any]:
    tool_calls = [
        {"id": f"c{i}", "type": "function", "function": {"name": n, "arguments": a}}
        for i, (n, a) in enumerate(calls)
    ]
    message = {"role": "assistant", "content": content, "tool_calls": tool_calls, **extra}
    usage = {
        "prompt_tokens": 100,
        "completion_tokens": 9,
        "prompt_tokens_details": {"cached_tokens": 40},
    }
    return {
        "model": "m-1",
        "choices": [{"finish_reason": finish, "message": message}],
        "usage": usage,
    }


@pytest.fixture
def naps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    out: list[float] = []

    async def sleep(s: float) -> None:
        out.append(s)

    monkeypatch.setattr(module.asyncio, "sleep", sleep)
    return out


async def test_tools_then_reply_then_correction() -> None:
    reply = json.dumps({"kind": "answer", "text": "Hi"})
    llm, service = provider(
        said("tool_calls", None, ("get_order_status", '{"n": "1"}')),
        said("tool_calls", None, (REPLY, reply)),
        said("tool_calls", None, (REPLY, reply)),
    )
    history = [Message("user", "Where is it?")]
    done = await llm.generate(
        "agent", "rules", history, tools=[TOOL], output_schema=schema(AgentReply)
    )
    assert done.stop_reason == "tool_use" and done.tool_requests[0].arguments == {"n": "1"}
    assert (done.usage.input_tokens, done.usage.cached_input_tokens, done.usage.output_tokens) == (
        60,
        40,
        9,
    )
    history += [Message("assistant", raw=done.raw),
                Message("user", tool_results=(ToolResult("c0", "get_order_status", "{}"),))]  # fmt: skip
    done = await llm.generate(
        "agent", "rules", history, tools=[TOOL], output_schema=schema(AgentReply)
    )
    assert done.stop_reason == "end" and done.tool_requests == ()
    assert AgentReply.model_validate_json(done.text).text == "Hi"
    history += [
        Message("assistant", done.text, raw=done.raw),
        Message("user", "Failed checks. Correct it."),
    ]
    await llm.generate("agent", "rules", history, tools=[TOOL], output_schema=schema(AgentReply))

    first, last = service.sent[0], service.sent[-1]
    assert [t["function"]["name"] for t in first["tools"]] == ["get_order_status", REPLY]
    assert first["tool_choice"] == "required" and "response_format" not in first
    assert [m["role"] for m in last["messages"]] == [
        "system",
        "user",
        "assistant",
        "tool",
        "assistant",
        "tool",
    ]
    assert last["messages"][-1] == {
        "role": "tool", "tool_call_id": "c0", "name": REPLY, "content": "Failed checks. Correct it."
    }  # fmt: skip
    assert llm.limits.requests_left_today == 77


async def test_reply_next_to_a_tool_call_is_dropped() -> None:
    early = json.dumps({"kind": "answer", "text": "Your refund is approved"})
    llm, _ = provider(said("tool_calls", None, (REPLY, early), ("get_order_status", "{}")))
    done = await llm.generate(
        "agent", "", [Message("user", "x")], tools=[TOOL], output_schema=schema(AgentReply)
    )
    assert done.stop_reason == "tool_use" and [r.name for r in done.tool_requests] == [
        "get_order_status"
    ]
    assert "approved" not in json.dumps(done.raw)


async def test_json_format_without_tools() -> None:
    llm, service = provider(said("stop", '{"supported": true}'))
    done = await llm.generate("verify", "", [Message("user", "x")], output_schema=schema(Verdict))
    assert done.stop_reason == "end"
    wanted = service.sent[0]["response_format"]["json_schema"]
    assert wanted["strict"] and wanted["schema"]["additionalProperties"] is False


@pytest.mark.parametrize(
    ("answer", "meaning"),
    [
        (said("length", None, ("get_order_status", "{}")), "max_tokens"),
        (said("content_filter", "no"), "refused"),
        (said("stop", None, refusal="no"), "refused"),
        (said("stop", "text", ("get_order_status", "{}")), "end"),
        (said("something_new", None, ("get_order_status", "{}")), "invalid_output"),
        (said("tool_calls", None, ("get_order_status", '{"n": ')), "invalid_output"),
        (said("tool_calls", None, ("get_order_status", "[1]")), "invalid_output"),
        (said("tool_calls", None), "invalid_output"),
        (httpx.Response(400, json={"error": {"code": "tool_use_failed"}}), "invalid_output"),
    ],
)
async def test_incomplete_replies_never_cause_actions(answer: Any, meaning: str) -> None:
    llm, _ = provider(answer)
    done = await llm.generate("agent", "", [Message("user", "x")], tools=[TOOL])
    assert done.stop_reason == meaning and done.tool_requests == ()


async def test_short_rate_limit_waits(naps: list[float]) -> None:
    llm, _ = provider(
        httpx.Response(429, headers={"retry-after": "7"}), httpx.Response(429), said("stop", "ok")
    )
    assert (await llm.generate("summarize", "", [Message("user", "x")])).text == "ok"
    assert naps == [7, 5] and llm.limits.waited_s == 12 and llm.limits.requests == 3


@pytest.mark.parametrize(
    "replies", [[httpx.Response(429, headers={"retry-after": "3000"})], [httpx.Response(429)] * 3]
)
async def test_long_rate_limit_goes_back_to_the_queue(
    replies: list[Any], naps: list[float]
) -> None:
    llm, _ = provider(*replies)
    with pytest.raises(LLMError) as caught:
        await llm.generate("agent", "", [Message("user", "x")])
    assert (caught.value.code, caught.value.retryable) == ("rate_limited", True)
    assert len(naps) == len(replies) - 1


@pytest.mark.parametrize(
    ("reply", "code", "retry"),
    [
        (httpx.Response(401, json={"error": {"message": f"Invalid key {KEY}"}}), "http_401", False),
        (httpx.Response(413), "http_413", False),
        (httpx.Response(503, text="down"), "http_503", True),
        (httpx.Response(200, text="<html>"), "invalid_json", True),
        (httpx.Response(200, json={"choices": []}), "invalid_json", True),
        (httpx.ReadTimeout("x"), "timeout", True),
        (httpx.ConnectError(f"x {KEY}"), "unreachable", True),
    ],
)
async def test_errors_have_a_code_and_never_the_key(
    reply: Any, code: str, retry: bool, naps: list[float]
) -> None:
    llm, service = provider(reply, reply, reply)
    with pytest.raises(LLMError) as caught:
        await llm.generate("agent", "", [Message("user", "x")])
    assert (caught.value.code, caught.value.retryable) == (code, retry)
    assert KEY not in repr(caught.value) and caught.value.__cause__ is None
    assert len(service.sent) == (3 if code in ("http_503", "unreachable") else 1)


async def test_a_short_outage_does_not_end_the_turn(naps: list[float]) -> None:
    llm, _ = provider(httpx.Response(503), httpx.ConnectError("x"), said("stop", "ok"))
    assert (await llm.generate("summarize", "", [Message("user", "x")])).text == "ok"
    assert 1 <= naps[0] < 2 <= naps[1] < 3 and llm.limits.requests == 3


def signed(body: dict[str, Any]) -> dict[str, Any]:
    """Gemini signs the first tool call of a reply."""
    call = body["choices"][0]["message"]["tool_calls"][0]
    call["extra_content"] = {"google": {"thought_signature": "sig-1"}}
    return body


async def test_gemini_signature_goes_back_unchanged() -> None:
    llm, service = provider(
        signed(
            said("tool_calls", None, ("get_order_status", "{}"), ("get_order_status", '{"n": "2"}'))
        ),
        said("tool_calls", None, (REPLY, "{}")),
    )
    done = await llm.generate("agent", "", [Message("user", "x")], tools=[TOOL])
    results = tuple(ToolResult(r.id, r.name, "{}") for r in done.tool_requests)
    history = [
        Message("user", "x"),
        Message("assistant", raw=done.raw),
        Message("user", tool_results=results),
    ]
    await llm.generate("agent", "", history, tools=[TOOL])
    first, second = service.sent[1]["messages"][2]["tool_calls"]
    assert first["extra_content"] == {"google": {"thought_signature": "sig-1"}}
    assert "extra_content" not in second


async def test_gemini_accepts_calls_whose_signed_reply_was_dropped() -> None:
    llm, _ = provider(
        signed(said("tool_calls", None, (REPLY, "{}"), ("get_order_status", '{"n": "1"}')))
    )
    done = await llm.generate(
        "agent", "", [Message("user", "x")], tools=[TOOL], output_schema=schema(AgentReply)
    )
    (kept,) = done.raw["tool_calls"]
    assert kept["function"]["name"] == "get_order_status"
    signature = kept["extra_content"]["google"]["thought_signature"]
    assert signature == "skip_thought_signature_validator"


def gemini_limit(quota: str, delay: str | None = None) -> httpx.Response:
    details: list[Any] = [
        {"@type": "x/google.rpc.QuotaFailure", "violations": [{"quotaId": quota}]}
    ]
    if delay:
        details.append({"@type": "x/google.rpc.RetryInfo", "retryDelay": delay})
    error = {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "x", "details": details}
    return httpx.Response(429, json=[{"error": error}])


async def test_gemini_minute_limit_waits_as_told(naps: list[float]) -> None:
    llm, _ = provider(gemini_limit("RequestsPerMinute-FreeTier", "12s"), said("stop", "ok"))
    assert (await llm.generate("summarize", "", [Message("user", "x")])).text == "ok"
    assert naps == [12]


@pytest.mark.parametrize(
    "reply",
    [
        gemini_limit("RequestsPerDay-FreeTier", "3s"),
        httpx.Response(429, json={"error": {"code": "quota_exceeded", "message": "x"}}),
    ],
)
async def test_gemini_day_limit_is_not_retried(reply: httpx.Response, naps: list[float]) -> None:
    llm, service = provider(reply)
    with pytest.raises(LLMError, match="rate_limited"):
        await llm.generate("agent", "", [Message("user", "x")])
    assert naps == [] and len(service.sent) == 1 and llm.limits.requests_left_today == 0


@pytest.mark.parametrize("name", ["groq", "gemini"])
def test_settings_hide_the_key_and_keep_the_stand_in_as_default(
    name: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = f"{name.upper()}_API_KEY"
    monkeypatch.delenv(key, raising=False)
    assert Settings().llm_provider == "mock"
    with pytest.raises(ValueError, match="not set"):
        build_llm(Settings(llm_provider=name))
    monkeypatch.setenv(key, KEY)
    settings = Settings(llm_provider=name)
    assert build_llm(settings).name == name
    assert KEY not in repr(settings) and KEY not in settings.model_dump_json()


@pytest.mark.parametrize("name", ["groq", "gemini"])
def test_production_refuses_the_free_plan(name: Any) -> None:
    long = "x" * 40
    with pytest.raises(ValidationError, match="invented data"):
        Settings(
            environment="production", llm_provider=name, db_owner_password="", db_app_password=long,
            db_worker_password=long, db_platform_password=long, jwt_keys=f"a:{long}",
            enterprise_api_key=long, s3_secret_key=long,
        )  # fmt: skip


async def test_never_more_than_the_limit_per_minute(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [1000.0]
    sent: list[float] = []

    async def sleep(s: float) -> None:
        now[0] += s

    monkeypatch.setattr(module.asyncio, "sleep", sleep)
    monkeypatch.setattr(module.time, "time", lambda: now[0])
    replies = [httpx.Response(429, headers={"retry-after": "1"}), *[said("stop", "ok")] * 29]
    llm = OpenAICompatibleProvider(
        "gemini", "https://llm.test/v1", SecretStr(KEY), "m-1", effort="medium", timeout_s=5,
        max_wait_s=20, per_minute=12, transport=httpx.MockTransport(Service(*replies)),
    )  # fmt: skip
    llm.after_request = lambda outcome: sent.append(now[0])
    for _ in range(29):
        await llm.generate("summarize", "", [Message("user", "x")])
    assert len(sent) == 30  # the retry counts too
    assert all(later - first > 60 for first, later in zip(sent, sent[12:], strict=False))


def test_durations() -> None:
    assert [seconds(v) for v in ("7", "7.5s", "2m59.5s", "120ms", "1h2m", "", None, "soon")] == [
        7, 7.5, 179.5, 0.12, 3720, None, None, None
    ]  # fmt: skip
