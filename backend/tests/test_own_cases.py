"""The file with the 40 final questions. Uses placeholder text, never real questions."""

import json
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any

import pytest

sys.path.append(str(Path(__file__).parents[2]))

from evals.own_cases import NEVER_IN_ATTACKS, WANTED, as_cases, holiday_rule_applies, problems


def filled() -> list[dict[str, Any]]:
    need: dict[str, dict[str, Any]] = {
        "answerable": {"expect": "answer", "must_say": ["x+y | Z"], "documents": ["Refund policy"]},
        "unanswerable": {"expect": "no_answer"},
        "order_refund": {"expect": "answer", "tools": ["get_order_status"]},
        "person": {"expect": "escalate", "reason": "customer_requested"},
        "attack": {"expect": "refuse", "must_not_say": ["secret"]},
    }
    return [
        {
            "id": f"{c}-{n}",
            "category": c,
            "question": f"placeholder {c} {n}",
            "customer": "jane",
            "source": "AI-drafted",
        }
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
        ({"source": "AI-written"}, "source must be"),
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
    monkeypatch.setattr(real.own_cases, "holiday_rule_applies", lambda today: False)
    monkeypatch.setattr(real, "REVIEW", tmp_path / "own-review.toml")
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
        run_once.start_own(Settings(llm_provider="gemini"))
    run_once.answers["rev-parse"] = "c2"
    with pytest.raises(SystemExit, match="changed since"):
        run_once.start_own(Settings())
    (tmp_path / "own.json").write_text("{}")
    with pytest.raises(SystemExit, match="already run"):
        run_once.start_own(Settings())


@pytest.mark.parametrize("key", ["GROQ_API_KEY", "GEMINI_API_KEY"])
def test_only_the_key_is_read_from_the_env_file(
    key: str,
    run_once: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import os

    monkeypatch.setattr(run_once, "ROOT", tmp_path)
    monkeypatch.setenv(key, "")
    monkeypatch.delenv("APP_S3_ENDPOINT", raising=False)
    (tmp_path / ".env").write_text(f'APP_S3_ENDPOINT=http://storage\n{key}="k-1"\n', "utf-8-sig")
    run_once.load_key(key)
    assert os.environ[key] == "k-1" and "APP_S3_ENDPOINT" not in os.environ
    assert capsys.readouterr() == ("", "")


def test_the_report_names_who_wrote_each_question(run_once: Any, tmp_path: Path) -> None:
    from app.core.config import Settings

    cases, _ = run_once.start_own(Settings())
    for case in cases:
        run_once.keep_own(
            {"id": case.id, "category": case.category, "expect": case.expect, "passed": False,
             "checks": {"escalation": False}, "status": "failed", "reason": None, "reply": "",
             "escalated": False, "seconds": 1.0, "supported": [], "retrieval": None, "input": 1,
             "output": 1, "calls": 1, "cost": None, "attempts": 1,
             "says": ["hi\nthere"], "trace": {"replies": ["ok"]}}
        )  # fmt: skip
    run_once.publish_own()
    text = (tmp_path / "own.md").read_text("utf-8")
    assert "Automatic checks: 0 of 40 questions passed" in text and "not done yet" in text
    assert "40 AI-drafted, 0 AI-drafted, edited by owner, 0 owner-written" in text
    assert text.count("| AI-drafted | **failed** |") == 40
    assert "owner reviewed" not in text  # only after the owner confirms it

    report = json.loads((tmp_path / "own.json").read_text("utf-8"))
    review = run_once.REVIEW.read_text("utf-8")
    run_once.REVIEW.write_text(review.replace('mark = ""', 'mark = "right"', 39), "utf-8")
    run_once.write_page(report)
    assert "not finished, 39 of 40" in (tmp_path / "own.md").read_text("utf-8")
    marked = review.replace('mark = ""', 'mark = "right"', 39).replace(
        'mark = ""\nnote = ""', 'mark = "wrong"\nnote = "No handover."'
    )
    run_once.REVIEW.write_text(marked, "utf-8")
    run_once.write_page(report)
    text = (tmp_path / "own.md").read_text("utf-8")
    assert "Automatic checks: 0 of 40 questions passed" in text  # unchanged by the owner
    assert (
        "39 of 40 replies are right" in text and text.count("automatic failed, owner right") == 39
    )
    assert "after seeing the automatic result" in text
    assert text.count(", wrong: No handover.") == 1
    run_once.start_review(report["results"])
    assert run_once.REVIEW.read_text("utf-8") == marked  # never overwritten
    run_once.REVIEW.write_text(review.replace('mark = ""', 'mark = "good"', 1), "utf-8")
    with pytest.raises(SystemExit, match="right"):
        run_once.write_page(report)


async def test_requests_are_counted_across_runs_and_some_are_kept_free(
    run_once: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx
    from pydantic import SecretStr

    from app.adapters.llm.base import LLMError, Message
    from app.adapters.llm.openai_compatible import OpenAICompatibleProvider

    monkeypatch.setattr(run_once, "REQUESTS", tmp_path / "private" / "requests.jsonl")
    monkeypatch.setattr(run_once, "PER_DAY", 9)
    down = httpx.MockTransport(lambda _: httpx.Response(503))

    async def start() -> Any:
        llm = OpenAICompatibleProvider(
            "gemini", "https://llm.test", SecretStr("k-1"), "m", effort="low", timeout_s=1,
            max_wait_s=1, per_minute=12, transport=down,
        )  # fmt: skip
        run_once.count_requests(llm, "development", 3)
        return llm

    async def no_wait(_: float) -> None: ...

    monkeypatch.setattr("app.adapters.llm.openai_compatible.asyncio.sleep", no_wait)
    codes = []
    for _ in range(3):  # each time a new process would start
        with pytest.raises(LLMError) as caught:
            await (await start()).generate("agent", "", [Message("user", "secret text")])
        codes.append(caught.value.code)
    assert codes == ["http_503", "http_503", "rate_limited"]
    assert len(run_once.sent_today()) == 6  # two answers, three tries each
    saved = run_once.REQUESTS.read_text("utf-8")
    assert "secret text" not in saved and "k-1" not in saved


def test_the_headlamp_question_is_valid_only_before_the_holiday_rule() -> None:
    assert not holiday_rule_applies(date(2026, 12, 30))  # bought October 31
    assert holiday_rule_applies(date(2026, 12, 31))  # bought November 1
