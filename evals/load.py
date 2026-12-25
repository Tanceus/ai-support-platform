"""Load test. Starts its own API, worker and simulator against its own database.

    cd backend && PYTHONPATH=..:. uv run python -m evals.load

Two parts. 100 customers chat at the same time (NFR-4, NFR-3), then staff pages are read at a
steady rate (NFR-1). The model is the stand-in with an artificial delay per call.
"""

import argparse
import asyncio
import json
import os
import platform
import random
import subprocess
import sys
import time
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import httpx

from app.adapters.enterprise import build_enterprise
from app.cli import provision
from app.container import build_container
from app.core.config import Settings
from app.core.db import worker_database
from app.core.security import create_access_token, new_tenant_token, sha256
from app.modules.identity.service import AUDIENCE, Principal, tenant_by_slug
from app.modules.knowledge import service as knowledge
from app.worker.main import build_runner
from evals.run import REPORTS, ROOT, admin, in_process

DATABASE = "support_load"
API, SIM = 8020, 58410
MODEL_DELAY_S = 1.0
QUESTIONS = [
    "How long does standard shipping take?", "How many days do I have to return an item?",
    "What does express shipping cost?", "Do you rent skis?", "Where is my order NW-1040?",
    "How do I wash a waterproof jacket?", "What does Summit Club cost?", "Hello",
]  # fmt: skip


def percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * p))]


async def prepare(settings: Settings, customers: int) -> tuple[list[str], list[str]]:
    """Creates the organization, its documents and signed-in people."""
    knowledge.parse_isolated = in_process
    enterprise = build_enterprise(settings)
    app = build_container(settings, enterprise=enterprise)
    worker = build_container(settings, worker_database(settings), enterprise)
    await app.storage.ensure_bucket()  # type: ignore[attr-defined]
    # The simulator's account name must match, so that orders exist.
    await app.identity.register("northwind", "Load test", "a@example.com", "A", uuid4().hex, None)
    async with app.database.global_tx() as db:
        tenant = await tenant_by_slug(db, "northwind")
    if tenant is None:
        raise RuntimeError("The organization was not created.")
    tokens = []

    async def sign_in(db: Any, user: Any) -> str:
        family = uuid4()
        await db.insert(
            "sessions", user_id=user, family_id=family,
            token_hash=sha256(new_tenant_token(tenant["id"])),
            expires_at=datetime.fromtimestamp(time.time() + 7200, UTC),
        )  # fmt: skip
        return create_access_token(
            settings, user, AUDIENCE, tid=str(tenant["id"]), sid=str(family)
        )[0]

    async with app.database.tenant_tx(tenant["id"]) as db:
        boss = await db.val("SELECT id FROM users")
        workspace = await db.val("SELECT id FROM workspaces")
        staff = []
        for n in range(20):  # one person may send 300 requests a minute
            manager = await db.insert(
                "users", email=f"m{n}@example.com", display_name="M", role="manager",
                password_hash="x",
            )  # fmt: skip
            await db.insert("workspace_members", workspace_id=workspace, user_id=manager["id"])
            staff.append(await sign_in(db, manager["id"]))
        for n in range(customers):
            customer = await db.insert(
                "customers", email=f"c{n}@example.com", display_name=f"Customer {n}"
            )
            user = await db.insert(
                "users", email=f"c{n}@example.com", display_name=f"Customer {n}", role="customer",
                password_hash="x", customer_id=customer["id"],
            )  # fmt: skip
            tokens.append(await sign_in(db, user["id"]))
        who = Principal(boss, tenant["id"], "admin", None, uuid4(), "A")
        for d in json.loads((ROOT / "demo/documents.json").read_text("utf-8"))["northwind"]:
            content = (ROOT / "demo/northwind" / d["file"]).read_bytes()
            await app.knowledge.upload(
                db, who, workspace, d["title"], d["category"], d["visibility"], d["file"], content
            )
    await build_runner(worker).drain()
    return tokens, staff


async def chat(
    client: httpx.AsyncClient, token: str, start: float, until: float, out: dict[str, list[float]]
) -> None:
    """Asks, waits for the reply on the live stream as the web app does, reads it, asks again."""
    headers = {"Authorization": f"Bearer {token}"}
    await asyncio.sleep(start)
    conversation = None
    stream, replied, status = None, asyncio.Event(), "ai_active"

    async def listen(path: str) -> None:
        nonlocal status
        async with client.stream("GET", path, headers=headers, timeout=None) as r:
            if r.status_code != 200:
                out["errors"].append(r.status_code)
                return
            async for line in r.aiter_lines():
                if line.startswith("data: ") and '"ai_working"' in line:
                    status = json.loads(line[6:])["status"]
                if line.startswith("data: ") and '"author"' in line:
                    message = json.loads(line[6:])
                    if message.get("author") in ("ai", "system"):
                        replied.set()

    while time.perf_counter() < until:
        began = time.perf_counter()
        body = {"content": random.choice(QUESTIONS)}
        path = f"/conversations/{conversation}/messages" if conversation else "/conversations"
        r = await client.post(path, headers=headers, json=body)
        out["accept"].append(time.perf_counter() - began)
        if r.status_code not in (201, 202):
            out["errors"].append(r.status_code)
            await asyncio.sleep(5)
            continue
        if conversation is None:
            conversation = r.json()["id"]
            stream = asyncio.create_task(listen(f"/conversations/{conversation}/events"))
        try:
            await asyncio.wait_for(replied.wait(), 60)
            out["reply"].append(time.perf_counter() - began)
        except TimeoutError:
            out["timeouts"].append(60)
        replied.clear()
        await asyncio.sleep(1)
        if stream and status != "ai_active":
            # A person took over, so the AI is right to stay silent. Ask in a new conversation.
            out["handovers"].append(1)
            stream.cancel()
            conversation, stream, status = None, None, "ai_active"
        await asyncio.sleep(random.uniform(15, 30))
    if stream:
        stream.cancel()


async def steady(
    client: httpx.AsyncClient, tokens: list[str], rate: int, seconds: int
) -> tuple[dict[str, list[float]], int]:
    """Sends at a fixed rate, no matter how fast the answers come."""
    paths = ["/conversations", "/escalations", "/tickets", "/approvals", "/me", "/documents"]
    times: dict[str, list[float]] = {p: [] for p in paths}
    errors = 0

    async def one(path: str, token: str, due: float) -> None:
        nonlocal errors
        headers = {"Authorization": f"Bearer {token}"}
        r = await client.get(path, headers=headers)
        # From the planned time, so that a queue on this side counts too.
        times[path].append(time.perf_counter() - due)
        errors += r.status_code != 200

    began, tasks = time.perf_counter(), []
    for n in range(rate * seconds):
        due = began + n / rate
        await asyncio.sleep(max(0, due - time.perf_counter()))
        tasks.append(asyncio.create_task(one(paths[n % len(paths)], tokens[n % len(tokens)], due)))
    await asyncio.gather(*tasks)
    return times, errors


async def measure(tokens: list[str], staff: list[str], seconds: int) -> dict[str, Any]:
    limits = httpx.Limits(max_connections=400)
    base = f"http://127.0.0.1:{API}/api/v1"
    out: dict[str, list[float]] = {"accept": [], "reply": [], "errors": [], "timeouts": [], "handovers": []}
    async with httpx.AsyncClient(base_url=base, timeout=30, limits=limits) as client:
        await asyncio.gather(*(client.get("/me", headers={"Authorization": f"Bearer {t}"}) for t in tokens[:8]))
        until = time.perf_counter() + seconds
        await asyncio.gather(
            *(chat(client, t, n * 20 / len(tokens), until, out) for n, t in enumerate(tokens))
        )
        rate = 50
        times, errors = await steady(client, staff, rate, 30)
    return {"chat": out, "pages": times, "page_errors": errors, "page_rate": rate}


def metric(name: str, values: list[float], p: float, target: float | None = None) -> dict[str, Any]:
    value = round(percentile(values, p), 3) if values else None
    met = None if target is None or value is None else value < target
    return {"name": name, "value": value, "unit": "seconds", "sample_size": len(values), "target": target, "met": met}


def wait_for(url: str) -> None:
    for _ in range(120):
        try:
            if httpx.get(url, timeout=2).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    raise RuntimeError(f"{url} did not start")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--customers", type=int, default=100)
    parser.add_argument("--seconds", type=int, default=75)
    args = parser.parse_args()
    settings = Settings(
        db_name=DATABASE, s3_bucket="test", log_level="ERROR",
        enterprise_url=f"http://127.0.0.1:{SIM}",
    )  # fmt: skip
    asyncio.run(admin(settings, f"DROP DATABASE IF EXISTS {DATABASE} WITH (FORCE)"))
    asyncio.run(admin(settings, f"CREATE DATABASE {DATABASE}"))
    env = {
        **os.environ, "APP_DB_NAME": DATABASE, "APP_S3_BUCKET": "test", "APP_LOG_LEVEL": "ERROR",
        "APP_ENTERPRISE_URL": settings.enterprise_url, "APP_MOCK_LLM_DELAY_S": str(MODEL_DELAY_S),
    }  # fmt: skip
    backend = ROOT / "backend"
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True, cwd=backend, env=env)
    asyncio.run(provision(settings))
    processes: list[subprocess.Popen[bytes]] = []

    def start(*command: str) -> None:
        processes.append(subprocess.Popen([sys.executable, "-m", *command], cwd=backend, env=env))

    try:
        start("uvicorn", "simulator.main:app", "--port", str(SIM), "--no-access-log")
        wait_for(f"http://127.0.0.1:{SIM}/health")
        tokens, staff = asyncio.run(prepare(settings, args.customers))
        start("uvicorn", "app.main:create_app", "--factory", "--port", str(API), "--no-access-log")
        start("app.worker.main")
        wait_for(f"http://127.0.0.1:{API}/ready")
        wait_for("http://127.0.0.1:9101/metrics")  # the worker has loaded its models
        found = asyncio.run(measure(tokens, staff, args.seconds))
    finally:
        for p in processes:
            p.terminate()
        for p in processes:
            p.wait(20)
        asyncio.run(admin(settings, f"DROP DATABASE IF EXISTS {DATABASE} WITH (FORCE)"))
    c, pages = found["chat"], [t for v in found["pages"].values() for t in v]
    report = {
        "provider": "mock", "model": f"stand-in with {MODEL_DELAY_S:.0f} s added per call",
        "date": datetime.now(UTC).date().isoformat(),
        "machine": f"{platform.system()}, {os.cpu_count()} logical CPUs",
        "setup": {"customers": args.customers, "seconds": args.seconds, "api_processes": 1, "workers": 1,
                  "page_requests_per_second": found["page_rate"]},
        "limitations": [
            "The model is a stand-in, so reply times say what the platform adds, not what a real model needs.",
            "The load generator, databases and application share one computer that also ran other programs.",
            "Each customer reads for 15 to 30 seconds between questions and keeps one live stream open.",
        ],
        "summary": [
            metric("Message accepted, 95th percentile", c["accept"], 0.95),
            metric("Reply shown, median", c["reply"], 0.5),
            metric("Reply shown, 95th percentile", c["reply"], 0.95, 12),
            metric("Staff pages, median", pages, 0.5),
            metric("Staff pages, 95th percentile", pages, 0.95, 0.2),
            {"name": "Chat requests that failed", "value": len(c["errors"]), "unit": "count", "sample_size": len(c["accept"])},
            {"name": "Replies that took over 60 s", "value": len(c["timeouts"]), "unit": "count", "sample_size": len(c["accept"])},
            {"name": "Conversations handed to a person", "value": len(c["handovers"]), "unit": "count", "sample_size": len(c["accept"])},
            {"name": "Staff page requests that failed", "value": found["page_errors"], "unit": "count", "sample_size": len(pages)},
        ],
        "pages": {k: round(percentile(v, 0.95), 3) for k, v in found["pages"].items()},
    }  # fmt: skip
    print(json.dumps(report, indent=1))
    REPORTS.mkdir(exist_ok=True)
    (REPORTS / "performance.json").write_text(json.dumps(report, indent=1) + "\n", "utf-8", newline="\n")


if __name__ == "__main__":
    main()
