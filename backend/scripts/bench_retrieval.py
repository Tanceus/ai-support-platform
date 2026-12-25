"""Recall and latency of each retrieval stage on the Northwind documents, with the real models.

Run: PYTHONPATH=. uv run python scripts/bench_retrieval.py   (needs the test template database)
"""

import asyncio
import json
import statistics
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

import asyncpg

from app.adapters.models import build_models
from app.core.config import Settings
from app.core.db import Db, app_database
from app.modules.knowledge.chunking import chunk_blocks
from app.modules.knowledge.parsing import MEDIA_TYPES, parse_isolated
from app.modules.retrieval.service import RetrievalService

ROOT = Path(__file__).parents[2]
S = Settings(db_name="support_bench_retrieval")


async def load(db: Db, embeddings: Any) -> dict[str, Any]:
    workspace = (await db.insert("workspaces", name="bench"))["id"]
    user = await db.insert(
        "users",
        email="b@example.com",
        display_name="b",
        password_hash="x",
        role="admin",
    )
    names = {}
    for doc in json.loads((ROOT / "demo/documents.json").read_text("utf8"))["northwind"]:
        path = ROOT / "demo/northwind" / doc["file"]
        kind = path.suffix[1:]
        chunks = chunk_blocks(await parse_isolated(kind, path.read_bytes()))
        vectors = await embeddings.embed(
            ["\n".join(p for p in (doc["title"], c.heading, c.content) if p) for c in chunks]
        )
        row = await db.insert(
            "documents", workspace_id=workspace, title=doc["title"], category=doc["category"],
            visibility=doc["visibility"], created_by=user["id"],
        )  # fmt: skip
        version = await db.insert(
            "document_versions", document_id=row["id"], version_no=1, file_name=doc["file"],
            media_type=MEDIA_TYPES[kind], size_bytes=1, sha256=b"x", storage_key="x", status="ready",
        )  # fmt: skip
        await db.run(
            "UPDATE documents SET current_version_id = :v WHERE id = :d",
            v=version["id"],
            d=row["id"],
        )
        for n, (c, v) in enumerate(zip(chunks, vectors, strict=True)):
            chunk = await db.insert(
                "chunks", version_id=version["id"], ordinal=n, heading_path=c.heading, page=c.page,
                content=c.content, token_count=c.tokens,
            )  # fmt: skip
            await db.run(
                """INSERT INTO chunk_embeddings (tenant_id, chunk_id, model, embedding)
                   VALUES (:t, :c, :m, CAST(:e AS vector))""",
                t=db.tenant_id, c=chunk["id"], m=embeddings.name, e=str(v),
            )  # fmt: skip
            names[chunk["id"]] = f"{doc['title']} > {c.heading or ''} {c.content}"
    return {"workspace": workspace, "names": names}


def relevant(name: str, wanted: list[str]) -> bool:
    title, _, rest = name.partition(" > ")
    for w in wanted:
        w_title, _, w_section = w.partition(" > ")
        if title == w_title and w_section.lower() in rest.lower():
            return True
    return False


async def main() -> None:
    owner = {
        "host": S.db_host,
        "port": S.db_port,
        "user": S.db_owner,
        "password": S.db_owner_password,
    }
    root = await asyncpg.connect(database="postgres", **owner)
    await root.execute("DROP DATABASE IF EXISTS support_bench_retrieval WITH (FORCE)")
    await root.execute("CREATE DATABASE support_bench_retrieval TEMPLATE support_test_template")
    own = await asyncpg.connect(database=S.db_name, **owner)
    tenant = uuid4()
    await own.execute("INSERT INTO tenants (id, slug, name) VALUES ($1, 'bench', 'bench')", tenant)
    await own.close()
    embeddings, reranker = build_models(S)
    service = RetrievalService(embeddings, reranker)
    database = app_database(S)
    dataset = json.loads((ROOT / "evals/datasets/retrieval.json").read_text("utf8"))
    cases = dataset["cases"]
    ranks: dict[str, list[int | None]] = {
        k: [] for k in ("semantic", "keyword", "fused", "reranked")
    }
    times: list[float] = []
    samples: list[dict[str, float]] = []
    negatives: list[dict[str, float]] = []
    async with database.tenant_tx(tenant) as db:
        data = await load(db, embeddings)
        filters = {"workspace": data["workspace"], "internal": False, "category": None}
        await service.search(db, "warm up", data["workspace"], internal=False)
        for question, wanted in cases:
            t = time.perf_counter()
            hits = await service.search(db, question, data["workspace"], internal=False)
            times.append((time.perf_counter() - t) * 1000)
            by_fused = sorted(hits, key=lambda h: -h.fused_score)
            orders = {
                "semantic": [i for i, _ in await service.semantic(db, question, filters)],
                "keyword": [i for i, _ in await service.keyword(db, question, filters)],
                "fused": [h.chunk_id for h in by_fused],
                "reranked": [h.chunk_id for h in hits],
            }
            for stage, ids in orders.items():
                found = [n for n, i in enumerate(ids, 1) if relevant(data["names"][i], wanted)]
                ranks[stage].append(found[0] if found else None)
            samples.append(
                {
                    "used": any(
                        h.selected and relevant(data["names"][h.chunk_id], wanted) for h in hits
                    ),
                    "rerank": max(
                        (h.rerank_score or 0 for h in hits
                         if relevant(data["names"][h.chunk_id], wanted)), default=0,
                    ),
                    "semantic": max((h.semantic_score or 0 for h in hits), default=0),
                }
            )  # fmt: skip
        for question in dataset["unanswerable"]:
            hits = await service.search(db, question, data["workspace"], internal=False)
            negatives.append(
                {
                    "used": any(h.selected for h in hits),
                    "rerank": max((h.rerank_score or 0 for h in hits), default=0),
                    "semantic": max((h.semantic_score or 0 for h in hits), default=0),
                }
            )
    n = len(cases)
    stages = {
        stage: {
            **{
                f"recall_at_{k}": round(sum(1 for r in rs if r and r <= k) / n, 3)
                for k in (1, 3, 6)
            },
            "mrr": round(sum(1 / r for r in rs if r) / n, 3),
        }
        for stage, rs in ranks.items()
    }
    sweep = [
        {
            "threshold": t,
            **{
                f"{name}_{half}": round(statistics.mean(r["rerank"] >= t for r in rows[o::2]), 2)
                for name, rows in (("answerable_kept", samples), ("unanswerable_passed", negatives))
                for o, half in ((0, "tuning"), (1, "check"))
            },
        }
        for t in (0.0001, 0.0003, 0.001, 0.003, 0.01, 0.03, 0.1, 0.3)
    ]
    report = {
        "questions": n,
        "chunks": len(data["names"]),
        "stages": stages,
        "threshold_sweep": sweep,
        "rule_in_use": {
            "rerank_at_least": reranker.threshold,
            "or_similarity_at_least": embeddings.strong_match,
            "answerable_kept": round(statistics.mean(r["used"] for r in samples), 3),
            "unanswerable_passed": round(statistics.mean(r["used"] for r in negatives), 3),
        },
        "search_p50_ms": round(statistics.median(times)),
        "search_p95_ms": round(sorted(times)[int(0.95 * n)]),
    }
    (ROOT / "evals/reports/retrieval.json").write_text(json.dumps(report, indent=2), "utf8")
    print(
        json.dumps(report["stages"]),
        report["rule_in_use"],
        report["search_p50_ms"],
        report["search_p95_ms"],
    )
    print(*sweep, sep="\n")
    for label, rows in (("answerable", samples), ("unanswerable", negatives)):
        for score in ("rerank", "semantic"):
            print(label, score, sorted(round(r[score], 4) for r in rows))
    await database.close()
    await root.execute("DROP DATABASE support_bench_retrieval WITH (FORCE)")
    await root.close()


if __name__ == "__main__":
    asyncio.run(main())
