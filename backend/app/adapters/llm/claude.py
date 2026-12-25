from typing import Any, cast

import anthropic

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
from app.core.config import Settings

_STOP: dict[str, StopReason] = {
    "end_turn": "end",
    "tool_use": "tool_use",
    "max_tokens": "max_tokens",
    "refusal": "refused",
    "schema_enforcement_failed": "invalid_output",
}


class ClaudeProvider:
    name = "anthropic"

    def __init__(self, settings: Settings, client: anthropic.AsyncAnthropic | None = None) -> None:
        self._settings = settings
        # Credentials come from the environment, normally ANTHROPIC_API_KEY.
        self._client = client or anthropic.AsyncAnthropic(
            timeout=settings.llm_timeout_s, max_retries=2
        )

    def model_for(self, purpose: Purpose) -> str:
        s = self._settings
        return {
            "agent": s.llm_agent_model,
            "verify": s.llm_verify_model,
            "summarize": s.llm_summary_model,
        }[purpose]

    async def generate(
        self,
        purpose: Purpose,
        system: str,
        messages: list[Message],
        *,
        tools: list[ToolSpec] | None = None,
        output_schema: dict[str, Any] | None = None,
    ) -> Completion:
        output_config: dict[str, Any] = {"effort": self._settings.llm_effort}
        if output_schema:
            output_config["format"] = {
                "type": "json_schema",
                "schema": strict_schema(output_schema),
            }
        request: dict[str, Any] = {
            "model": self.model_for(purpose),
            "max_tokens": 8000,
            "system": system,
            "messages": [self._message(m) for m in messages],
            "thinking": {"type": "adaptive"},
            "output_config": output_config,
            "cache_control": {"type": "ephemeral"},
            # If a safety classifier declines by mistake, the API retries on another model.
            "betas": ["server-side-fallback-2026-07-01"],
            "fallbacks": "default",
        }
        if tools:
            request["tools"] = [
                {
                    "name": t.name,
                    "description": t.description,
                    "input_schema": strict_schema(t.schema),
                    "strict": True,
                }
                for t in tools
            ]
        try:
            response = await self._client.beta.messages.create(**request)
        except anthropic.APITimeoutError as exc:
            raise LLMError("timeout", True) from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError("unreachable", True) from exc
        except anthropic.RateLimitError as exc:
            raise LLMError("rate_limited", True) from exc
        except anthropic.APIStatusError as exc:
            raise LLMError(f"http_{exc.status_code}", exc.status_code >= 500) from exc

        stop = _STOP.get(response.stop_reason or "", "invalid_output")
        text = [b.text for b in response.content if b.type == "text"]
        requests = tuple(
            ToolRequest(b.id, b.name, cast(dict[str, Any], b.input))
            for b in response.content
            if b.type == "tool_use"
        )
        usage = response.usage
        return Completion(
            text=text[-1] if output_schema and text else "\n".join(text),
            stop_reason=stop,
            model=response.model,
            # Only a complete tool_use reply may cause actions.
            tool_requests=requests if stop == "tool_use" else (),
            usage=Usage(
                usage.input_tokens,
                usage.cache_read_input_tokens or 0,
                usage.cache_creation_input_tokens or 0,
                usage.output_tokens,
            ),
            raw=response.content,
        )

    @staticmethod
    def _message(m: Message) -> dict[str, Any]:
        if m.raw is not None:
            return {"role": m.role, "content": m.raw}
        if m.tool_results:
            content: list[dict[str, Any]] = [
                {
                    "type": "tool_result",
                    "tool_use_id": r.id,
                    "content": r.content,
                    "is_error": r.is_error,
                }
                for r in m.tool_results
            ]
            if m.text:
                content.append({"type": "text", "text": m.text})
            return {"role": m.role, "content": content}
        return {"role": m.role, "content": m.text}
