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


@pytest.fixture
def run_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    from evals import real

    answers = {"status": "", "rev-parse": "c1"}
    monkeypatch.setattr(real, "REPORTS", tmp_path)
    monkeypatch.setattr(real, "PROGRESS", tmp_path / "own-run.jsonl")
    monkeypatch.setattr(real, "git", lambda *c: answers[c[0]])
    monkeypatch.setattr(real.own_cases, "read", lambda: filled())
    monkeypatch.setattr(real, "answers", answers, raising=False)
    return real


def test_the_run_is_tied_to_one_version_and_happens_once(run_once: Any, tmp_path: Path) -> None:
    from app.core.config import Settings

    run_once.answers["status"] = " M backend/app/main.py"
    with pytest.raises(SystemExit, match="Commit all changes"):
        run_once.start_own(Settings())
    run_once.answers["status"] = "?? evals/reports/own-run.jsonl"
    left, done = run_once.start_own(Settings())
    assert len(left) == 40 and done == []
    run_once.keep_own({"id": left[0].id})
    left, done = run_once.start_own(Settings())  # goes on after an interruption
    assert len(left) == 39 and len(done) == 1
    with pytest.raises(SystemExit, match="changed since"):
        run_once.start_own(Settings(groq_model="another"))
    run_once.answers["rev-parse"] = "c2"
    with pytest.raises(SystemExit, match="changed since"):
        run_once.start_own(Settings())
    (tmp_path / "own.json").write_text("{}")
    with pytest.raises(SystemExit, match="already run"):
        run_once.start_own(Settings())


def test_only_the_key_is_read_from_the_env_file(
    run_once: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import os

    monkeypatch.setattr(run_once, "ROOT", tmp_path)
    monkeypatch.setenv("GROQ_API_KEY", "")
    monkeypatch.delenv("APP_S3_ENDPOINT", raising=False)
    (tmp_path / ".env").write_text(
        'APP_S3_ENDPOINT=http://storage\nGROQ_API_KEY="k-1"\n', "utf-8-sig"
    )
    run_once.load_key()
    assert os.environ["GROQ_API_KEY"] == "k-1" and "APP_S3_ENDPOINT" not in os.environ
    assert capsys.readouterr() == ("", "")
