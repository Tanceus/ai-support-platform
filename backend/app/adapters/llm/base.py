"""What the application needs from a language model, independent of any vendor."""

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

Purpose = Literal["agent", "verify", "summarize"]
StopReason = Literal["end", "tool_use", "max_tokens", "refused", "invalid_output"]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    schema: dict[str, Any]


@dataclass(frozen=True)
class ToolRequest:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class ToolResult:
    id: str
    name: str
    content: str
    is_error: bool = False


@dataclass(frozen=True)
class Message:
    role: Literal["user", "assistant"]
    text: str = ""
    tool_results: tuple[ToolResult, ...] = ()
    # The provider's own reply, sent back unchanged so that its reasoning stays valid.
    raw: Any = None


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    cached_input_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True)
class Completion:
    text: str
    stop_reason: StopReason
    model: str
    tool_requests: tuple[ToolRequest, ...] = ()
    usage: Usage = field(default_factory=Usage)
    raw: Any = None


class LLMError(Exception):
    """`retryable` is false when the same request would fail again."""

    def __init__(self, code: str, retryable: bool) -> None:
        super().__init__(code)
        self.code, self.retryable = code, retryable


class LLMProvider(Protocol):
    name: str

    def model_for(self, purpose: Purpose) -> str: ...

    async def generate(
        self,
        purpose: Purpose,
        system: str,
        messages: list[Message],
        *,
        tools: list[ToolSpec] | None = None,
        output_schema: dict[str, Any] | None = None,
    ) -> Completion: ...


_KEEP = {"type", "properties", "required", "items", "enum", "description", "anyOf", "const"}


def strict_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Reduce a Pydantic schema to what strict mode accepts. Our own validation checks the rest."""

    def clean(node: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {k: v for k, v in node.items() if k in _KEEP}
        if "anyOf" in out:
            out["anyOf"] = [clean(n) for n in out["anyOf"]]
        if "items" in out:
            out["items"] = clean(out["items"])
        if out.get("type") == "object":
            out["properties"] = {k: clean(v) for k, v in out.get("properties", {}).items()}
            out["required"] = list(out["properties"])
            out["additionalProperties"] = False
        return out

    return clean(schema)
