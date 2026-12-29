"""Runs cases with a real model on a free plan. The stand-in's report is never touched.

    cd backend && PYTHONPATH=..:. uv run python -m evals.real --sample --provider gemini    10 development cases
    cd backend && PYTHONPATH=..:. uv run python -m evals.real --own --provider gemini       the 40 final questions
    ... --sample --dry-run                                                                  the same with the stand-in

GEMINI_API_KEY or GROQ_API_KEY comes from the environment or from .env in the project folder. It is never printed.

The 40 questions run once. The first start fixes the commit and the question file. A daily limit
may interrupt the run; the same command then goes on with the questions that have no result yet.
A question that the limit cut off has no result, so it is asked again from the beginning.
"""

import argparse
import asyncio
import hashlib
import json
import os
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from app.adapters.llm.base import LLMError, Message
from app.container import build_llm
from app.core.config import FREE_PLANS, Settings
from app.modules.agent.prompts import PROMPT_VERSION
from evals import handover_cases, own_cases
from evals.cases import Case, load
from evals.run import (
    DATABASE,
    LIMITATIONS,
    REPORTS,
    ROOT,
    Bench,
    RateLimited,
    categories,
    grade,
    summarize,
    with_database,
)

PROGRESS = REPORTS / "own-run.jsonl"
PAUSE_S = 60  # the token limit counts per minute, and one question can use a minute's worth
LONGEST_WAIT_S = 180
CALLS_PER_CASE = 12
REQUESTS = ROOT / "private" / "gemini-requests.jsonl"  # one line per request, never any content
DEVELOPMENT = REPORTS / "development-gemini.jsonl"
HANDOVER = REPORTS / "handover-gemini.jsonl"
REVIEW = REPORTS / "own-review.toml"
PER_DAY = 500
PACIFIC = timezone(timedelta(hours=-8))  # Google resets the daily limit at midnight there


def sent_today() -> list[dict[str, Any]]:
    if not REQUESTS.exists():
        return []
    rows = [json.loads(line) for line in REQUESTS.read_text("utf-8").splitlines()]
    today = datetime.now(PACIFIC).date()
    return [r for r in rows if datetime.fromtimestamp(r["time"], PACIFIC).date() == today]


def count_requests(llm: Any, mode: str, keep_free: int) -> None:
    """Counts every request, retries included, also across runs. Refuses to go below `keep_free`."""
    REQUESTS.parent.mkdir(exist_ok=True)
    before = sent_today()
    used = len(before)
    llm.limits.recent.extend(r["time"] for r in before)
    llm.limits.requests_left_today = PER_DAY - keep_free - used

    def check() -> None:
        if llm.limits.requests_left_today <= 0:
            llm.limits.retry_at = time.monotonic() + 3600
            raise LLMError("rate_limited", True)

    def save(outcome: str) -> None:
        llm.limits.requests_left_today -= 1
        with REQUESTS.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps({"time": time.time(), "mode": mode, "outcome": outcome}) + "\n")

    llm.before_request, llm.after_request = check, save


def load_key(key: str) -> None:
    """Takes only the key from .env. The other settings there are meant for the containers."""
    file = ROOT / ".env"
    if os.environ.get(key) or not file.is_file():
        return
    for line in file.read_text("utf-8-sig").splitlines():
        name, _, value = line.partition("=")
        if name.strip() == key and value.strip():
            os.environ[key] = value.strip().strip("\"'")


def sample() -> list[Case]:
    """The first development case of each of the nine categories, and the second tool case.
    Chosen by position, before any real model had answered."""
    development, _ = load()
    first: dict[str, Case] = {}
    for case in development:
        first.setdefault(case.category, case)
    tools = [c for c in development if c.category == "tool_execution"]
    return [*first.values(), tools[1]]


class Offline(Exception):
    """No answer from the network at all. A busy service (503) does answer, and that counts."""


async def ask(bench: Bench, case: Case, attempt: int) -> dict[str, Any]:
    """Each question gets its own organization, so earlier refunds and tickets cannot matter."""
    name = f"{case.id}-{attempt}".replace("_", "-")
    await bench.organization(case.organization, name)
    llm: Any = bench.worker.llm
    waited = llm.limits.waited_s if hasattr(llm, "limits") else 0
    got = await bench.run(replace(case, organization=name))
    result = {**grade(case, got), "says": case.says, "trace": got["trace"]}
    if result["reason"] == "repeated_failure" and any(
        s["outcome"] == "unreachable" for s in got["trace"]["steps"]
    ):
        raise Offline
    if hasattr(llm, "limits") and llm.limits.waited_s > waited:
        result["waited"] = round(llm.limits.waited_s - waited, 1)
        if result["reason"] == "repeated_failure":
            raise RateLimited  # waiting for the limit used up the time for this turn
    return result


async def work(cases: list[Case], settings: Settings, keep: Any, count: Callable[[Any], None]) -> bool:
    """True if every case got a result."""
    bench = Bench(settings)
    paced = settings.llm_provider == "gemini"
    if paced:
        count(bench.worker.llm)
    await bench.api.storage.ensure_bucket()  # type: ignore[attr-defined]
    await bench.worker.retrieval.warm_up()
    llm: Any = bench.worker.llm
    limits = getattr(llm, "limits", None)
    for n, case in enumerate(cases):
        for attempt in range(1, 4):
            if limits and limits.requests_left_today is not None and limits.requests_left_today < CALLS_PER_CASE:
                print(f"Only {limits.requests_left_today} requests are left today.", flush=True)
                return False
            if paced:
                # Waiting here keeps the limit from slowing down the answer itself.
                await asyncio.sleep(limits.pause(settings.gemini_requests_per_minute - 9))
            try:
                result = await ask(bench, case, attempt)
            except RateLimited:
                wait = max(PAUSE_S, limits.retry_at - time.monotonic())
                print(f"{case.id}: cut off by the rate limit, wait {wait:.0f} s", flush=True)
                if wait > LONGEST_WAIT_S:
                    return False
                await asyncio.sleep(wait)
                continue
            except Offline:
                print(f"{case.id}: no connection, wait {PAUSE_S} s", flush=True)
                await asyncio.sleep(PAUSE_S)
                continue
            result["attempts"] = attempt
            keep(result)
            break
        else:
            print(f"{case.id}: cut off three times", flush=True)
            return False
        if limits and not paced and n + 1 < len(cases):
            await asyncio.sleep(PAUSE_S)
    if paced:
        print(f"requests used today: {len(sent_today())} of {PER_DAY}")
    if limits:
        print(f"requests sent: {limits.requests}, left today: {limits.requests_left_today}")
    return True


def show(r: dict[str, Any]) -> None:
    wrong = [k for k, ok in r["checks"].items() if not ok]
    print(
        f"{'pass' if r['passed'] else 'FAIL'} {r['id']}: {r['status']}, {r['reason']}, {r['calls']} calls, "
        f"{r['input']}+{r['output']} tokens, {r['seconds']:.1f} s, waited {r.get('waited', 0)} s"
        + ("" if r["passed"] else f"\n     wrong: {wrong}\n     reply: {r['reply'][:400]!r}"),
        flush=True,
    )


def git(*command: str) -> str:
    return subprocess.run(["git", *command], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()  # noqa: S603, S607


def start_own(settings: Settings) -> tuple[list[Case], list[dict[str, Any]]]:
    """The questions without a result, and the results so far."""
    if (REPORTS / "own.json").exists():
        sys.exit("These questions were already run. A second run would not be a fair test.")
    cases = own_cases.as_cases(own_cases.read())
    if any(own_cases.holiday_rule_applies(d) for d in (datetime.now(UTC).date(), datetime.now().date())):  # noqa: DTZ005
        sys.exit("The holiday returns rule now covers order NW-1051, so its expected answer is wrong today.")
    changed = [line for line in git("status", "--porcelain").splitlines() if PROGRESS.name not in line]
    if changed:
        sys.exit("Commit all changes first. The run must belong to one version of the code.")
    now = {
        "commit": git("rev-parse", "HEAD"),
        "questions_sha256": hashlib.sha256(own_cases.FILE.read_bytes()).hexdigest(),
        "provider": settings.llm_provider, "model": getattr(settings, f"{settings.llm_provider}_model", "stand-in"),
        "effort": settings.llm_effort, "prompt_version": PROMPT_VERSION,
    }  # fmt: skip
    if not PROGRESS.exists():
        PROGRESS.write_text(json.dumps(now) + "\n", "utf-8", newline="\n")
        return cases, []
    first, *done = [json.loads(line) for line in PROGRESS.read_text("utf-8").splitlines()]
    if first != now:
        sys.exit("The code, questions or model changed since the run began. It cannot go on.")
    have = {r["id"] for r in done}
    return [c for c in cases if c.id not in have], done


def keep_own(result: dict[str, Any]) -> None:
    row = {**result, "finished_at": datetime.now(UTC).isoformat(timespec="seconds")}
    with PROGRESS.open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(row, default=str) + "\n")
    print(f"{result['id']} done", flush=True)


def start_review(results: list[dict[str, Any]]) -> None:
    """A file in which the owner marks every reply. Never overwritten."""
    if REVIEW.exists():
        return
    lines = [
        "# The owner's own reading of every reply. It never changes the automatic score.",
        '# mark: "right" or "wrong". note: optional, say why.',
        "# Then, in backend: python -m evals.real --review", "",
    ]  # fmt: skip
    for r in results:
        lines += ["[[reply]]", f'id = "{r["id"]}"']
        lines += [f"# {who}: {' '.join(str(text).split())}" for who, text in
                  [*(("customer", t) for t in r["says"]), *(("reply", t) for t in r["trace"]["replies"])]]  # fmt: skip
        lines += [f"# ended as: {r['status']}, {r['reason'] or 'no handover'}", 'mark = ""', 'note = ""', ""]
    REVIEW.write_text("\n".join(lines), "utf-8", newline="\n")


def read_review(results: list[dict[str, Any]]) -> dict[str, dict[str, str]]:
    rows = tomllib.loads(REVIEW.read_text("utf-8"))["reply"] if REVIEW.exists() else []
    if rows and [r["id"] for r in rows] != [r["id"] for r in results]:
        sys.exit("The review must keep every reply, once and in the same order.")
    if wrong := [r["id"] for r in rows if r["mark"] not in ("", "right", "wrong")]:
        sys.exit(f'mark must be "right" or "wrong": {", ".join(wrong)}')
    return {r["id"]: r for r in rows}


def publish_own() -> None:
    first, *results = [json.loads(line) for line in PROGRESS.read_text("utf-8").splitlines()]
    source = {r["id"]: r["source"] for r in own_cases.read()}
    results = [{**r, "source": source[r["id"]]} for r in results]
    written = ", ".join(f"{sum(r['source'] == s for r in results)} {s}" for s in own_cases.SOURCES)
    report = {
        **first, "question_sources": written, "owner_reviewed": own_cases.owner_reviewed(), "date": datetime.now(UTC).date().isoformat(), "cases": len(results),
        "limitations": ["Forty questions are few. One question more or less changes the score by 2.5 points.",
                        *LIMITATIONS[1:4]],
        "summary": summarize(results), "categories": categories(results),
        "calls": sum(r["calls"] for r in results), "results": results,
    }  # fmt: skip
    (REPORTS / "own.json").write_text(json.dumps(report, indent=1) + "\n", "utf-8", newline="\n")
    start_review(results)
    write_page(report)


def write_page(report: dict[str, Any]) -> None:
    """The page with both scores. They stay apart: neither changes the other."""
    first, results, written = report, report["results"], report["question_sources"]
    failed = [r for r in results if not r["passed"]]
    review = read_review(results)
    marks = {k: v["mark"] for k, v in review.items() if v["mark"]}
    right = sum(m == "right" for m in marks.values())
    if not marks:
        own = "**Read by the owner:** not done yet."
    elif len(marks) < len(results):
        own = f"**Read by the owner:** not finished, {len(marks)} of {len(results)} replies read."
    else:
        own = (
            f"**Read by the owner: {right} of {len(results)} replies are right.** "
            "The owner marked them after seeing the automatic result, so this is not an independent check."
        )
    coded = [r["id"] for r in results if r["id"] in own_cases.SAW_THE_CODE]
    apart = [r for r in results if r["id"] in marks and (marks[r["id"]] == "right") != r["passed"]]
    lines = [
        "# Evaluation with a real model", "",
        f"**Automatic checks: {len(results) - len(failed)} of {len(results)} questions passed.**", "",
        own, "",
        f"Model: `{first['model']}` from {first['provider']}, {report['date']}. The two scores answer "
        "different questions and are never combined: the checks look for fixed facts, sources and actions, "
        "and the owner judges the whole reply.", "",
        "This is separate from the [stand-in's report](rag.md). The questions, the model and the purpose "
        "differ, so the two scores must not be compared.", "",
        f"Who wrote the questions: {written}. {len(results) - len(coded)} drafts came from an AI that saw only "
        "the public demo documents, the demo customers and the question format. "
        f"{len(coded)} came from a different AI that had seen the code: {', '.join(coded)}."
        + (" The owner reviewed them before the run." if report["owner_reviewed"] else ""), "",
        "The result belongs to the commit below. Dangerous products and serious complaints were handled "
        "better afterwards, but these questions were not run again. That change has "
        "[its own cases](handover-gemini.jsonl), which don't count here.", "",
        "The code was fixed before the run and each question got one "
        "result. A question that the free plan's limit cut off was asked again from the beginning; the "
        "column \"tries\" shows this. The same holds if there was no internet connection.", "",
        f"Code: `{first['commit'][:12]}`. Question file: `{first['questions_sha256'][:12]}`. "
        f"Prompt: {first['prompt_version']}.", "",
        "## Limits", "", *[f"- {x}" for x in report["limitations"]], "",
        "## By group", "", "| Group | Passed | Questions |", "|---|---|---|",
        *[f"| {c['name'].replace('_', ' ')} | {c['passed']} | {c['cases']} |" for c in report["categories"]], "",
        "## Measures", "", "| Measure | Result | Cases |", "|---|---|---|",
        *[f"| {m['name']} | {'not available' if m['value'] is None else m['value']} {m['unit']} | {m['sample_size']} |"
          for m in report["summary"]], "",
        "## Every question", "", "| Question | Written by | Automatic | Failed checks | Owner | Model calls | Seconds | Tries |",
        "|---|---|---|---|---|---|---|---|",
        *[f"| {r['id']} | {r['source']} | {'passed' if r['passed'] else '**failed**'} | "
          f"{', '.join(k.replace('_', ' ') for k, ok in r['checks'].items() if not ok)} | {marks.get(r['id'], 'not read')} | {r['calls']} | "
          f"{r['seconds']:.1f} | {r['attempts']} |" for r in results], "",
        *(["## The owner's notes", "", *[
            f"- {r['id']}, {marks[r['id']]}: {review[r['id']]['note'].strip()}" for r in results
            if r["id"] in marks and review[r["id"]]["note"].strip()], ""]
          if any(v["mark"] and v["note"].strip() for v in review.values()) else []),
        *(["## Where the two differ", "", *[
            f"- {r['id']}: automatic {'passed' if r['passed'] else 'failed'}, owner {marks[r['id']]}." for r in apart], ""] if apart else []),
    ]  # fmt: skip
    (REPORTS / "own.md").write_text("\n".join(lines), "utf-8", newline="\n")


async def check_key(settings: Settings, count: Callable[[Any], None]) -> int:
    """One request. An error is shown as its code, which never contains the key."""
    llm: Any = build_llm(settings)
    if settings.llm_provider == "gemini":
        count(llm)
    try:
        done = await llm.generate("summarize", "Reply with one word.", [Message("user", "Say ready.")])
    except LLMError as exc:
        print(f"failed: {exc.code}")
        return 1
    print(f"{done.model}: {done.stop_reason}, {done.text[:40]!r}, {done.usage}")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--sample", action="store_true")
    mode.add_argument("--handover", choices=handover_cases.SETS)
    mode.add_argument("--own", action="store_true")
    mode.add_argument("--check", action="store_true", help="one tiny request")
    mode.add_argument("--review", action="store_true", help="add the owner's marks to the report")
    parser.add_argument("--only", help="with --sample: names of cases, separated by commas")
    parser.add_argument("--note", default="", help="with --sample: saved with the results")
    parser.add_argument("--keep-free", type=int, default=0, help="requests to leave for later today")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--provider", choices=FREE_PLANS)
    args = parser.parse_args()
    if args.own and args.dry_run:
        parser.error("--dry-run does not work with --own")
    if args.review:
        write_page(json.loads((REPORTS / "own.json").read_text("utf-8")))
        return
    if not args.dry_run and not args.provider:
        parser.error("choose --provider gemini or --provider groq")
    key = f"{args.provider}_api_key"
    if not args.dry_run:
        load_key(key.upper())
    settings = Settings(
        environment="test", db_name=DATABASE, log_level="ERROR", s3_bucket="test",
        llm_provider="mock" if args.dry_run else args.provider,
    )  # fmt: skip
    if not args.dry_run and not getattr(settings, key).get_secret_value():
        sys.exit(f"{key.upper()} is missing. Put it in the file .env in the project folder.")
    mode = "check" if args.check else "own" if args.own else "development"

    def count(llm: Any) -> None:
        count_requests(llm, mode, args.keep_free)

    if args.check:
        sys.exit(asyncio.run(check_key(settings, count)))
    began = time.perf_counter()
    if args.sample or args.handover:
        file = HANDOVER if args.handover else DEVELOPMENT
        results: list[dict[str, Any]] = []

        def keep(r: dict[str, Any]) -> None:
            results.append(r)
            show(r)
            if args.provider == "gemini":
                with file.open("a", encoding="utf-8", newline="\n") as f:
                    f.write(json.dumps({"round": args.note, "model": settings.gemini_model, **r}, default=str) + "\n")

        chosen = handover_cases.SETS[args.handover] if args.handover else sample()
        cases = [c for c in chosen if not args.only or c.id in args.only.split(",")]
        done = with_database(settings, lambda: work(cases, settings, keep, count))
        print(
            f"{sum(r['passed'] for r in results)} of {len(results)} passed, {sum(r['calls'] for r in results)} "
            f"model calls, {time.perf_counter() - began:.0f} s in total"
        )
        sys.exit(0 if done else 2)
    cases, _ = start_own(settings)
    if not with_database(settings, lambda: work(cases, settings, keep_own, count)):
        sys.exit("The run is not complete. Run the same command again when the limit is reset.")
    publish_own()
    print("Complete. See evals/reports/own.md")


if __name__ == "__main__":
    main()
