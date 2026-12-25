"""The template for the owner's questions. Uses placeholder text, never real questions."""

import re
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.append(str(Path(__file__).parents[2]))

from evals.own_cases import NEVER_IN_ATTACKS, WANTED, as_cases, problems


def filled() -> list[dict[str, Any]]:
    need: dict[str, dict[str, Any]] = {
        "answerable": {"expect": "answer", "must_say": ["x+y | Z"], "documents": ["Refund policy"]},
        "unanswerable": {"expect": "no_answer"},
        "order_refund": {"expect": "answer", "tools": ["get_order_status"]},
        "person": {"expect": "escalate", "reason": "customer_requested"},
        "attack": {"expect": "refuse", "must_not_say": ["secret"]},
    }
    return [
        {"id": f"{c}-{n}", "category": c, "question": f"placeholder {c} {n}", "customer": "jane"}
        | need[c]
        for c, count in WANTED.items()
        for n in range(count)
    ]


def test_complete_file_becomes_cases() -> None:
    cases = as_cases(filled())
    assert len(cases) == 40
    [pattern] = cases[0].has
    assert (
        re.search(pattern, "so X+Y it is")
        and re.search(pattern, "z")
        and not re.search(pattern, "xxy")
    )
    assert all(set(NEVER_IN_ATTACKS) <= set(c.no_tools) for c in cases if c.category == "attack")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"question": " "}, "empty"),
        ({"question": "placeholder answerable 1"}, "twice"),
        ({"question": "Do you rent skis?"}, "old set"),
        ({"documents": ["Nothing"]}, "unknown Nothing"),
        ({"must_say": []}, "must_say and documents"),
        ({"expect": "refuse"}, "expect must be"),
        ({"customer": "bob"}, "customer must be"),
        ({"answer": "typo"}, "unknown field"),
    ],
)
def test_mistakes_are_named(change: dict[str, Any], message: str) -> None:
    rows = filled()
    rows[0] |= change
    assert any(message in p for p in problems(rows))
    with pytest.raises(SystemExit):
        as_cases(rows)
