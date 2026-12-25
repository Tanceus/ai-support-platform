"""Compare exact and indexed vector search under tenant filters, on 50,000 synthetic chunks.

Run: uv run python scripts/bench_vector_search.py   (needs the test template database)
"""

import asyncio
import json
import random
import statistics
import time
from pathlib import Path
from uuid import uuid4

import asyncpg

from app.core.config import Settings

BIG, SMALL, SMALL_TENANTS, DIM, QUERIES, K = 40_000, 500, 20, 384, 40, 40
S = Settings(db_name="support_bench")

LOAD = """
WITH w AS (INSERT INTO workspaces (tenant_id, name) VALUES ($1, 'b') RETURNING id),
 u AS (INSERT INTO users (tenant_id, email, display_name, password_hash, role)
       VALUES ($1, 'b@example.com', 'b', 'x', 'admin') RETURNING id),
 d AS (INSERT INTO documents (tenant_id, workspace_id, title, visibility, created_by)
       SELECT $1, w.id, 'b', 'public', u.id FROM w, u RETURNING id)
INSERT INTO document_versions (tenant_id, document_id, version_no, file_name, media_type,
                               size_bytes, sha256, storage_key, status)
SELECT $1, d.id, 1, 'b', 'text/plain', 1, 'x', 'k', 'ready' FROM d RETURNING id, document_id"""

# Points scattered around 200 shared centres, closer to real text than uniform noise.
CHUNKS = """
WITH new AS (
  INSERT INTO chunks (tenant_id, version_id, ordinal, content, token_count)
  SELECT $1, $2, n, 'synthetic ' || n, 2 FROM generate_series(1, $3::int) n RETURNING id, ordinal)
INSERT INTO chunk_embeddings (tenant_id, chunk_id, model, embedding)
SELECT $1, new.id, 'bench', (c.v + (SELECT array_agg((random() - 0.5) * 0.9 + 0 * i)
                                    FROM generate_series(1, 384) i WHERE new.ordinal > 0)::vector)
FROM new JOIN centres c ON c.id = new.ordinal % 200"""

EXACT = """
WITH eligible AS MATERIALIZED (
  SELECT c.id FROM chunks c JOIN documents d ON d.current_version_id = c.version_id
  WHERE d.deleted_at IS NULL)
SELECT e.chunk_id FROM eligible JOIN chunk_embeddings e ON e.chunk_id = eligible.id
  AND e.model = 'bench'
ORDER BY e.embedding <=> $1::text::vector LIMIT $2"""
# Left alone, the planner prefers a full sort here. These settings make it use the index.
FORCE = "SET enable_sort = off; SET enable_hashjoin = off; SET enable_mergejoin = off; "
INDEXED = """
SELECT e.chunk_id FROM chunk_embeddings e
WHERE e.model = 'bench' AND EXISTS (
  SELECT 1 FROM chunks c JOIN documents d ON d.current_version_id = c.version_id
  WHERE d.deleted_at IS NULL AND c.id = e.chunk_id)
ORDER BY e.embedding <=> $1::text::vector LIMIT $2"""


async def connect(user: str, password: str, db: str) -> asyncpg.Connection:
    return await asyncpg.connect(
        host=S.db_host, port=S.db_port, user=user, password=password, database=db
    )


async def main() -> None:
    root = await connect(S.db_owner, S.db_owner_password, "postgres")
    await root.execute("DROP DATABASE IF EXISTS support_bench WITH (FORCE)")
    await root.execute("CREATE DATABASE support_bench TEMPLATE support_test_template")
    db = await connect(S.db_owner, S.db_owner_password, "support_bench")
    await db.execute("DROP INDEX chunk_embeddings_hnsw_idx")
    await db.execute(
        """CREATE TABLE centres AS SELECT g AS id, (SELECT array_agg(random() - 0.5 + 0 * i)
           FROM generate_series(1, 384) i WHERE g >= 0)::vector(384) AS v FROM generate_series(0, 199) g"""
    )
    started = time.perf_counter()
    tenants = {}
    for name, size in [("big", BIG)] + [(f"small{i}", SMALL) for i in range(SMALL_TENANTS)]:
        tenant = uuid4()
        await db.execute(
            "INSERT INTO tenants (id, slug, name) VALUES ($1, $2::text, $2::text)", tenant, name
        )
        version = await db.fetchrow(LOAD, tenant)
        await db.execute(CHUNKS, tenant, version["id"], size)
        await db.execute(
            "UPDATE documents SET current_version_id = $1 WHERE id = $2",
            version["id"],
            version["document_id"],
        )
        tenants[name] = tenant
    loaded = time.perf_counter()
    await db.execute("SET maintenance_work_mem = '256MB'")
    await db.execute(
        """CREATE INDEX chunk_embeddings_hnsw_idx ON chunk_embeddings
           USING hnsw (embedding vector_cosine_ops)"""
    )
    await db.execute("ANALYZE")
    print(f"loaded in {loaded - started:.0f} s, indexed in {time.perf_counter() - loaded:.0f} s")
    rng = random.Random(7)
    centres = [r["v"] for r in await db.fetch("SELECT v::text AS v FROM centres ORDER BY id")]
    queries = [
        str([x + (rng.random() - 0.5) * 0.9 for x in json.loads(rng.choice(centres))])
        for _ in range(QUERIES)
    ]

    app = await connect("app_user", S.db_app_password, "support_bench")
    results = []
    for tenant in ("big", "small0"):
        await app.execute("RESET ALL")
        await app.execute("SELECT set_config('app.tenant_id', $1, false)", str(tenants[tenant]))
        truth = [{r[0] for r in await app.fetch(EXACT, q, K)} for q in queries]
        for label, sql, setup in (
            ("exact scan", EXACT, "RESET ALL"),
            (
                "index, no iterative scan",
                INDEXED,
                FORCE + "SET hnsw.iterative_scan = 'off'; SET hnsw.ef_search = 100",
            ),
            (
                "index, iterative scan",
                INDEXED,
                FORCE + "SET hnsw.iterative_scan = 'strict_order'; SET hnsw.ef_search = 100",
            ),
        ):
            await app.execute("SELECT '[1]'::vector")  # load the extension before SET
            await app.execute(setup)
            await app.execute("SELECT set_config('app.tenant_id', $1, false)", str(tenants[tenant]))
            plan = str(await app.fetch("EXPLAIN " + sql, queries[0], K))
            await app.fetch(sql, queries[0], K)
            times, recalls, counts = [], [], []
            for q, expected in zip(queries, truth, strict=True):
                t = time.perf_counter()
                found = {r[0] for r in await app.fetch(sql, q, K)}
                times.append((time.perf_counter() - t) * 1000)
                recalls.append(len(found & expected) / len(expected))
                counts.append(len(found))
            results.append(
                {
                    "tenant_chunks": BIG if tenant == "big" else SMALL,
                    "method": label,
                    "used_index": "hnsw" in plan,
                    "recall_at_40": round(statistics.mean(recalls), 3),
                    "rows_returned": round(statistics.mean(counts), 1),
                    "p50_ms": round(statistics.median(times), 1),
                    "p95_ms": round(sorted(times)[int(0.95 * QUERIES)], 1),
                }
            )
            print(results[-1])
    out = Path(__file__).parents[2] / "evals" / "reports" / "vector-search.json"
    out.write_text(
        json.dumps({"total_chunks": 50_000, "queries": QUERIES, "results": results}, indent=2)
    )
    await app.close()
    await db.close()
    await root.execute("DROP DATABASE support_bench WITH (FORCE)")
    await root.close()


asyncio.run(main())
