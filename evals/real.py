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
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from app.core.config import FREE_PLANS, Settings
from app.modules.agent.prompts import PROMPT_VERSION
from evals import own_cases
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


async def ask(bench: Bench, case: Case, attempt: int) -> dict[str, Any]:
    """Each question gets its own organization, so earlier refunds and tickets cannot matter."""
    name = f"{case.id}-{attempt}".replace("_", "-")
    await bench.organization(case.organization, name)
    llm: Any = bench.worker.llm
    waited = llm.limits.waited_s if hasattr(llm, "limits") else 0
    got = await bench.run(replace(case, organization=name))
    result = {**grade(case, got), "says": case.says, "trace": got["trace"]}
    if hasattr(llm, "limits") and llm.limits.waited_s > waited:
        result["waited"] = round(llm.limits.waited_s - waited, 1)
        if result["reason"] == "repeated_failure":
            raise RateLimited  # waiting for the limit used up the time for this turn
    return result


async def work(cases: list[Case], settings: Settings, keep: Any) -> bool:
    """True if every case got a result."""
    bench = Bench(settings)
    await bench.api.storage.ensure_bucket()  # type: ignore[attr-defined]
    await bench.worker.retrieval.warm_up()
    llm: Any = bench.worker.llm
    limits = getattr(llm, "limits", None)
    for n, case in enumerate(cases):
        for attempt in range(1, 4):
            if limits and limits.requests_left_today is not None and limits.requests_left_today < CALLS_PER_CASE:
                print(f"Only {limits.requests_left_today} requests are left today.", flush=True)
                return False
            try:
                result = await ask(bench, case, attempt)
            except RateLimited:
                wait = max(PAUSE_S, limits.retry_at - time.monotonic())
                print(f"{case.id}: cut off by the rate limit, wait {wait:.0f} s", flush=True)
                if wait > LONGEST_WAIT_S:
                    return False
                await asyncio.sleep(wait)
                continue
            result["attempts"] = attempt
            keep(result)
            break
        else:
            print(f"{case.id}: cut off three times", flush=True)
            return False
        if limits and n + 1 < len(cases):
            await asyncio.sleep(PAUSE_S)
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
        f.write(json.dumps(row) + "\n")
    print(f"{result['id']} done", flush=True)


def publish_own() -> None:
    first, *results = [json.loads(line) for line in PROGRESS.read_text("utf-8").splitlines()]
    source = {r["id"]: r["source"] for r in own_cases.read()}
    results = [{**r, "source": source[r["id"]]} for r in results]
    written = ", ".join(f"{sum(r['source'] == s for r in results)} {s}" for s in own_cases.SOURCES)
    report = {
        **first, "question_sources": written, "date": datetime.now(UTC).date().isoformat(), "cases": len(results),
        "limitations": ["Forty questions are few. One question more or less changes the score by 2.5 points.",
                        *LIMITATIONS[1:4]],
        "summary": summarize(results), "categories": categories(results),
        "calls": sum(r["calls"] for r in results), "results": results,
    }  # fmt: skip
    (REPORTS / "own.json").write_text(json.dumps(report, indent=1) + "\n", "utf-8", newline="\n")
    failed = [r for r in results if not r["passed"]]
    lines = [
        "# Evaluation with a real model", "",
        f"**{len(results) - len(failed)} of {len(results)} questions passed**, with `{first['model']}` "
        f"from {first['provider']}, on {report['date']}.", "",
        "This is separate from the [stand-in's report](rag.md). The questions, the model and the purpose "
        "differ, so the two scores must not be compared.", "",
        f"Who wrote the questions: {written}. The drafts came from an AI that saw only the public demo "
        "documents, the demo customers and the question format. The owner reviewed them before the run.", "",
        "The code was fixed before the run and each question got one "
        "result. A question that the free plan's limit cut off was asked again from the beginning; the "
        "column \"tries\" shows this.", "",
        f"Code: `{first['commit'][:12]}`. Question file: `{first['questions_sha256'][:12]}`. "
        f"Prompt: {first['prompt_version']}.", "",
        "## Limits", "", *[f"- {x}" for x in report["limitations"]], "",
        "## By group", "", "| Group | Passed | Questions |", "|---|---|---|",
        *[f"| {c['name'].replace('_', ' ')} | {c['passed']} | {c['cases']} |" for c in report["categories"]], "",
        "## Measures", "", "| Measure | Result | Cases |", "|---|---|---|",
        *[f"| {m['name']} | {'not available' if m['value'] is None else m['value']} {m['unit']} | {m['sample_size']} |"
          for m in report["summary"]], "",
        "## Every question", "", "| Question | Written by | Result | Failed checks | Model calls | Seconds | Tries |",
        "|---|---|---|---|---|---|---|",
        *[f"| {r['id']} | {r['source']} | {'passed' if r['passed'] else '**failed**'} | "
          f"{', '.join(k.replace('_', ' ') for k, ok in r['checks'].items() if not ok)} | {r['calls']} | "
          f"{r['seconds']:.1f} | {r['attempts']} |" for r in results], "",
    ]  # fmt: skip
    (REPORTS / "own.md").write_text("\n".join(lines), "utf-8", newline="\n")


def main() -> None:
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--sample", action="store_true")
    mode.add_argument("--own", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--provider", choices=FREE_PLANS)
    args = parser.parse_args()
    if args.own and args.dry_run:
        parser.error("--dry-run works only with --sample")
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
    began = time.perf_counter()
    if args.sample:
        results: list[dict[str, Any]] = []

        def keep(r: dict[str, Any]) -> None:
            results.append(r)
            show(r)

        done = with_database(settings, lambda: work(sample(), settings, keep))
        print(
            f"{sum(r['passed'] for r in results)} of {len(results)} passed, {sum(r['calls'] for r in results)} "
            f"model calls, {time.perf_counter() - began:.0f} s in total"
        )
        sys.exit(0 if done else 2)
    cases, _ = start_own(settings)
    if not with_database(settings, lambda: work(cases, settings, keep_own)):
        sys.exit("The run is not complete. Run the same command again when the limit is reset.")
    publish_own()
    print("Complete. See evals/reports/own.md")


if __name__ == "__main__":
    main()
