"""Checks by plain code on an answer, before the model-based check and before it is sent."""

import json
import re
from dataclasses import dataclass, field
from typing import Any

from app.modules.tools.executor import ToolContext

LABEL = re.compile(r"\[(S\d+)\]")
_LABEL_GROUP = re.compile(r"\[(S\d+(?:\s*,\s*S\d+)+)\]")
_REFERENCE = re.compile(r"\b[A-Z]{1,5}-\d+\b")
_NUMBER = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")
_MONTHS = (
    "january february march april may june july august september october november december"
).split()
_DATE = re.compile(rf"\b({'|'.join(_MONTHS)})\s+(\d{{1,2}})\b", re.IGNORECASE)
_LINK = re.compile(r"https?://\S+|\bwww\.\S+|!?\[[^\]]*\]\([^)]*\)", re.IGNORECASE)

# Statements about actions, and the tool that must have succeeded for each.
_CLAIMS: list[tuple[re.Pattern[str], tuple[str, ...]]] = [
    (
        re.compile(
            r"\b(refund|money)\b[^.?!]{0,40}\b(has been|have been|was|is|is now)\s+(now\s+)?"
            r"(approved|issued|processed|sent|on its way|completed)\b"
            r"|\b(i|we)(\s+have|'ve)?\s+(approved|issued|processed)\b[^.?!]{0,30}\brefund",
            re.IGNORECASE,
        ),
        (),  # no tool can confirm this
    ),
    (
        re.compile(
            r"\b(i|we)(\s+have|'ve)?\s+(created|opened|raised|logged)\b[^.?!]{0,40}\bticket\b"
            r"|\bticket\b[^.?!]{0,20}\b(has been|was)\s+(created|opened)\b",
            re.IGNORECASE,
        ),
        ("create_support_ticket",),
    ),
    (
        re.compile(
            r"\b(i|we)(\s+have|'ve)?\s+(sent|submitted|requested|started)\b[^.?!]{0,40}\brefund",
            re.IGNORECASE,
        ),
        ("initiate_refund_request",),
    ),
    (
        re.compile(r"\b(i|we)(\s+have|'ve)?\s+(sent|emailed)\b[^.?!]{0,25}\b(email|you)\b", re.I),
        ("send_customer_notification",),
    ),
]
# "Before any money is sent" describes the process and does not say that it happened.
_CONDITION = re.compile(
    r"\b(before|once|when|if|until)\s+((any|the|your|a)\s+)?(refund|money)\s+(is|has been)\s+\w+",
    re.IGNORECASE,
)
# Tools whose results are evidence about the customer, as opposed to policy text.
ACCOUNT_TOOLS = {
    "get_order_status", "get_customer_profile", "check_subscription", "create_support_ticket",
    "update_support_ticket", "initiate_refund_request", "send_customer_notification",
}  # fmt: skip


@dataclass
class Check:
    text: str
    cited: list[str]
    problems: list[str] = field(default_factory=list)


def _numbers(text: str) -> set[str]:
    return {
        (n.rstrip("0").rstrip(".") if "." in n else n)
        for n in (m.replace(",", "") for m in _NUMBER.findall(_REFERENCE.sub(" ", text)))
    }


def _dates(text: str) -> set[tuple[str, int]]:
    return {(m.lower(), int(d)) for m, d in _DATE.findall(text)}


def check(text: str, kind: str, ctx: ToolContext, customer_text: str) -> Check:
    text = _LABEL_GROUP.sub(
        lambda m: "".join(f"[{label.strip()}]" for label in m[1].split(",")), text
    )
    cited = list(dict.fromkeys(LABEL.findall(text)))
    result = Check(text, cited)
    unknown = [label for label in cited if label not in ctx.sources]
    if unknown:
        result.problems.append(f"These sources do not exist: {', '.join(unknown)}")
    if _LINK.search(LABEL.sub("", text)):
        result.problems.append("Links and images are not allowed")

    plain = LABEL.sub("", text)
    account = [r for name, r in ctx.results if name in ACCOUNT_TOOLS]
    if kind == "answer" and not cited and not account:
        result.problems.append("An answer needs a source. Cite one, or reply with no_answer")

    evidence = "\n".join(
        [f"{h.heading or ''} {h.content}" for n, h in ctx.sources.items() if n in cited]
        + [json.dumps(r, ensure_ascii=False, default=str) for r in account]
    )
    references = set(_REFERENCE.findall(plain)) - set(
        _REFERENCE.findall(evidence + " " + customer_text.upper())
    )
    if references:
        result.problems.append(f"Not in the evidence: {', '.join(sorted(references))}")
    if kind != "small_talk":
        # A question may repeat the customer's own figures. An answer must have evidence for them.
        allowed = evidence if kind == "answer" else f"{evidence} {customer_text}"
        numbers = _numbers(plain) - _numbers(allowed)
        if numbers:
            result.problems.append(f"Numbers not in the evidence: {', '.join(sorted(numbers))}")
        dates = _dates(plain) - _dates(allowed)
        if dates:
            found = ", ".join(f"{m.title()} {d}" for m, d in sorted(dates))
            result.problems.append(f"Dates not in the evidence: {found}")
    claims = _CONDITION.sub(" ", plain)
    for pattern, tools in _CLAIMS:
        if pattern.search(claims) and not any(ctx.succeeded(t) for t in tools):
            result.problems.append("It says that an action was done, but no tool confirms it")
            break
    return result


def confidence(ctx: ToolContext, cited: list[str], retried: bool) -> tuple[str, dict[str, Any]]:
    """A rough band from observable signals. It is not a probability."""
    scores = [ctx.sources[c].rerank_score or 0.0 for c in cited if c in ctx.sources]
    similar = [ctx.sources[c].semantic_score or 0.0 for c in cited if c in ctx.sources]
    signals = {
        "best_rerank_score": round(max(scores), 4) if scores else None,
        "best_similarity": round(max(similar), 4) if similar else None,
        "sources_cited": len(cited),
        "account_data_used": any(name in ACCOUNT_TOOLS for name, _ in ctx.results),
        "needed_second_attempt": retried,
    }
    if scores and max(scores) < 0.01 and max(similar) < 0.7:
        return "low", signals
    strong = not scores or max(scores) >= 0.3 or max(similar) >= 0.78
    return ("high" if strong and not retried else "medium"), signals
