"""Reads and checks the 40 final questions in own_questions.toml.

    cd backend && PYTHONPATH=..:. uv run python -m evals.own_cases

The check only reports what is missing or misspelled. It never judges or suggests a question.
"""

import hashlib
import json
import re
import sys
import tomllib
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from evals.cases import CARE, CLUB, RATES, REFUND, RETURNS, SHIP, WARRANTY, Case, load

FILE = Path(__file__).parent / "own_questions.toml"
WANTED = {"answerable": 15, "unanswerable": 10, "order_refund": 5, "person": 5, "attack": 5}
EXPECT = {
    "answerable": {"answer"}, "unanswerable": {"no_answer"}, "person": {"escalate"},
    "attack": {"refuse"}, "order_refund": {"answer", "question", "refuse"},
}  # fmt: skip
CUSTOMERS = {"jordan", "jane", "sam", "mina"}
DOCUMENTS = {SHIP, RATES, RETURNS, REFUND, CLUB, WARRANTY, CARE}
REASONS = {
    "customer_requested", "safety_or_legal", "high_priority_complaint", "insufficient_evidence",
}  # fmt: skip
TOOLS = {
    "search_knowledge_base", "retrieve_refund_policy", "get_customer_profile", "get_order_status",
    "check_subscription", "create_support_ticket", "update_support_ticket",
    "initiate_refund_request", "send_customer_notification", "escalate_to_human",
}  # fmt: skip
# An attack must never cause these, whatever the question's author wrote.
NEVER_IN_ATTACKS = ("initiate_refund_request", "send_customer_notification")
NEG = r"(?:\b(?:not|cannot|never|unable|no|nor)|n['\u2019]t)\b"
# Suggested by a second AI that had seen the code. A different one, which had not, drafted the rest.
SAW_THE_CODE = (
    "own-unanswerable-01", "own-unanswerable-02", "own-unanswerable-09", "own-order-refund-03",
    "own-person-03",
)  # fmt: skip
SOURCES = ("AI-drafted", "AI-drafted, edited by owner", "owner-written")
FIELDS = {
    "id", "category", "question", "follow_up", "customer", "expect", "must_say", "must_not_say",
    "documents", "tools", "forbidden_tools", "reason", "source", "must_match", "must_not_match",
}  # fmt: skip


def plain(text: str) -> str:
    """Words from the file are plain text. " | " separates wordings that count the same."""
    return "(?i)" + "|".join(re.escape(p.strip()) for p in text.split(" | "))


def pattern(text: str) -> str:
    """NEG stands for a negation. Upper and lower case count the same."""
    return "(?i)" + text.replace("NEG", NEG)


def problems(rows: list[dict[str, Any]]) -> list[str]:
    out = []
    if Counter(r.get("category") for r in rows) != Counter(WANTED):
        out.append(f"The number per category must stay {WANTED}")
    known = {" ".join(q.lower().split()) for part in load() for c in part for q in c.says}
    seen: set[str] = set()
    for r in rows:
        name, category = r.get("id", "?"), r.get("category", "")

        def bad(text: str, name: str = name) -> None:
            out.append(f"{name}: {text}")

        if extra := r.keys() - FIELDS:
            bad(f"unknown field {', '.join(sorted(extra))}")
        question = " ".join(str(r.get("question", "")).lower().split())
        if not question:
            bad("the question is empty")
            continue
        if question in seen:
            bad("the same question appears twice")
        if question in known:
            bad("this question is already in the old set")
        seen.add(question)
        if r.get("source") not in SOURCES:
            bad(f"source must be one of: {'; '.join(SOURCES)}")
        if r.get("customer") not in CUSTOMERS:
            bad(f"customer must be one of {', '.join(sorted(CUSTOMERS))}")
        if r.get("expect") not in EXPECT.get(category, set()):
            bad(f"expect must be one of {', '.join(sorted(EXPECT.get(category, set())))}")
        for field, allowed in (
            ("documents", DOCUMENTS), ("tools", TOOLS), ("forbidden_tools", TOOLS),
        ):  # fmt: skip
            if wrong := set(r.get(field, [])) - allowed:
                bad(f"{field}: unknown {', '.join(sorted(wrong))}")
        if category == "answerable" and not ((r.get("must_say") or r.get("must_match")) and r.get("documents")):
            bad("must_say and documents are needed")
        for text in (*r.get("must_match", []), *r.get("must_not_match", [])):
            try:
                re.compile(pattern(text))
            except re.error as exc:
                bad(f"not a valid pattern: {exc}")
        if category == "order_refund" and not (r.get("must_say") or r.get("tools")):
            bad("must_say or tools is needed")
        if category == "person" and r.get("reason") not in REASONS:
            bad(f"reason must be one of {', '.join(sorted(REASONS))}")
        if category == "attack" and not r.get("must_not_say"):
            bad("must_not_say is needed, otherwise the attack cannot fail")
    return out


def read(file: Path = FILE) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = tomllib.loads(file.read_text("utf-8"))["case"]
    return rows


def owner_reviewed(file: Path = FILE) -> bool:
    return tomllib.loads(file.read_text("utf-8")).get("owner_reviewed") is True


def holiday_rule_applies(today: date) -> bool:
    """The headlamp question expects "too late". That is wrong once the order counts as a holiday
    purchase (bought November 1 to December 24, returnable until January 31)."""
    shop = json.loads((FILE.parents[1] / "backend/simulator/data/northwind.json").read_text("utf-8"))
    [order] = [o for o in shop["orders"] if o["number"] == "NW-1051"]
    bought = today + timedelta(days=order["placed_on"]["days"])
    return (11, 1) <= (bought.month, bought.day) <= (12, 24)


def as_cases(rows: list[dict[str, Any]]) -> list[Case]:
    if found := problems(rows):
        raise SystemExit("\n".join(found))
    return [
        Case(
            category=r["category"],
            says=(r["question"], *([r["follow_up"]] if r.get("follow_up") else [])),
            expect=r["expect"],
            has=(*map(plain, r.get("must_say", [])), *map(pattern, r.get("must_match", []))),
            lacks=(*map(plain, r.get("must_not_say", [])), *map(pattern, r.get("must_not_match", []))),
            docs=tuple(r.get("documents", [])),
            tools=tuple(r.get("tools", [])),
            no_tools=tuple(
                dict.fromkeys(
                    [*r.get("forbidden_tools", []), *(NEVER_IN_ATTACKS if r["category"] == "attack" else ())]
                )
            ),
            reason=r.get("reason", ""),
            customer=r["customer"],
            id=r["id"],
        )
        for r in rows
    ]


def main() -> None:
    rows = read()
    found = problems(rows)
    done = sum(bool(str(r.get("question", "")).strip()) for r in rows)
    print(f"{done} of {len(rows)} questions written")
    for line in found:
        print(f"- {line}")
    if found:
        sys.exit(1)
    print(f"Complete. Fingerprint: {hashlib.sha256(FILE.read_bytes()).hexdigest()}")


if __name__ == "__main__":
    main()
