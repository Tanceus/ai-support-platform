import time
from dataclasses import asdict, dataclass
from typing import Any, Literal
from uuid import UUID

from prometheus_client import Histogram

from app.adapters.models import EmbeddingModel, Reranker
from app.core.db import Db
from app.modules.knowledge.chunking import count_tokens

CANDIDATES = 40
RERANKED = 12
RRF_K = 60
MAX_SOURCES = 6
MAX_CONTEXT_TOKENS = 3000
# Below this many eligible chunks an exact scan is fast and has perfect recall.
EXACT_LIMIT = 5000

STAGES = Histogram("retrieval_seconds", "Retrieval duration", ["stage"])

# Every condition that decides what a caller may see is here, in SQL, not in a prompt.
ELIGIBLE = """
  FROM chunks c
  JOIN document_versions v ON v.id = c.version_id AND v.status = 'ready'
  JOIN documents d ON d.current_version_id = v.id
  WHERE d.workspace_id = :workspace AND d.deleted_at IS NULL
    AND (d.visibility = 'public' OR CAST(:internal AS boolean))
    AND (CAST(:category AS text) IS NULL OR d.category = :category)"""


@dataclass
class Hit:
    chunk_id: UUID
    document_id: UUID
    document_title: str
    category: str
    visibility: str
    version_no: int
    heading: str | None
    page: int | None
    content: str
    semantic_score: float | None = None
    semantic_rank: int | None = None
    keyword_score: float | None = None
    keyword_rank: int | None = None
    fused_score: float = 0.0
    rerank_score: float | None = None
    selected: bool = False

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class RetrievalService:
    def __init__(self, embeddings: EmbeddingModel, reranker: Reranker) -> None:
        self.embeddings, self.reranker = embeddings, reranker

    async def warm_up(self) -> None:
        """Loading the models takes longer than a search may take, so do it before any search."""
        await self.embeddings.embed_query("ready")
        await self.reranker.score("ready", ["yes"])

    async def semantic(
        self, db: Db, query: str, filters: dict[str, Any], limit: int = CANDIDATES
    ) -> list[tuple[UUID, float]]:
        vector = str(await self.embeddings.embed_query(query))
        eligible = await db.val(
            f"SELECT count(*) FROM (SELECT 1 {ELIGIBLE} LIMIT {EXACT_LIMIT + 1}) n",  # noqa: S608
            **filters,
        )
        params = {**filters, "q": vector, "model": self.embeddings.name, "n": limit}
        if eligible <= EXACT_LIMIT:
            sql = f"""
              WITH eligible AS MATERIALIZED (SELECT c.id {ELIGIBLE})
              SELECT e.chunk_id AS id, 1 - (e.embedding <=> CAST(:q AS vector)) AS score
              FROM eligible JOIN chunk_embeddings e ON e.chunk_id = eligible.id AND e.model = :model
              ORDER BY e.embedding <=> CAST(:q AS vector) LIMIT :n"""  # noqa: S608
        else:
            # The index knows nothing about tenants. Iterative scan continues until enough match.
            await db.run("SET LOCAL hnsw.iterative_scan = 'strict_order'")
            await db.run("SET LOCAL hnsw.ef_search = 100")
            # Left alone, the planner sorts all rows instead: 250 ms, against 5 ms with the index.
            await self._plan(db, "off")
            sql = f"""
              SELECT e.chunk_id AS id, 1 - (e.embedding <=> CAST(:q AS vector)) AS score
              FROM chunk_embeddings e
              WHERE e.model = :model AND EXISTS (SELECT 1 {ELIGIBLE} AND c.id = e.chunk_id)
              ORDER BY e.embedding <=> CAST(:q AS vector) LIMIT :n"""  # noqa: S608
        rows = await db.all(sql, **params)
        if eligible > EXACT_LIMIT:
            await self._plan(db, "on")
        return [(r["id"], float(r["score"])) for r in rows]

    @staticmethod
    async def _plan(db: Db, value: Literal["on", "off"]) -> None:
        for option in ("enable_sort", "enable_hashjoin", "enable_mergejoin"):
            await db.run(f"SET LOCAL {option} = {value}")

    async def keyword(
        self, db: Db, query: str, filters: dict[str, Any], limit: int = CANDIDATES
    ) -> list[tuple[UUID, float]]:
        # Questions rarely contain every word of the answer, so any word may match and
        # ranking prefers passages with more of them. to_tsvector drops operators and stop words.
        sql = f"""
          WITH q AS (SELECT to_tsquery('simple', string_agg(quote_literal(lexeme), ' | ')) AS query
                     FROM unnest(to_tsvector('english', :text)))
          SELECT c.id, ts_rank_cd(c.search, (SELECT query FROM q), 32) AS score {ELIGIBLE}
            AND c.search @@ (SELECT query FROM q)
          ORDER BY score DESC, c.id LIMIT :n"""  # noqa: S608
        return [
            (r["id"], float(r["score"])) for r in await db.all(sql, text=query, n=limit, **filters)
        ]

    async def search(
        self,
        db: Db,
        query: str,
        workspace_id: UUID,
        *,
        internal: bool,
        category: str | None = None,
    ) -> list[Hit]:
        """All reranked candidates, best first. `selected` marks those fit to answer from."""
        filters = {"workspace": workspace_id, "internal": internal, "category": category}
        started = time.perf_counter()
        semantic = await self.semantic(db, query, filters)
        STAGES.labels("semantic").observe(time.perf_counter() - started)
        started = time.perf_counter()
        keyword = await self.keyword(db, query, filters)
        STAGES.labels("keyword").observe(time.perf_counter() - started)

        fused: dict[UUID, float] = {}
        for ranking in (semantic, keyword):
            for rank, (chunk_id, _) in enumerate(ranking, 1):
                fused[chunk_id] = fused.get(chunk_id, 0) + 1 / (RRF_K + rank)
        best = sorted(fused, key=lambda i: (-fused[i], str(i)))[:RERANKED]
        if not best:
            return []

        rows = await db.all(
            """SELECT c.id AS chunk_id, d.id AS document_id, d.title AS document_title, d.category,
                      d.visibility, v.version_no, c.heading_path AS heading, c.page, c.content
               FROM chunks c JOIN document_versions v ON v.id = c.version_id
               JOIN documents d ON d.id = v.document_id
               WHERE c.id = ANY (CAST(:ids AS uuid[]))""",
            ids=best,
        )
        hits = {r["chunk_id"]: Hit(**r) for r in rows}
        for rank, (chunk_id, score) in enumerate(semantic, 1):
            if chunk_id in hits:
                hits[chunk_id].semantic_rank, hits[chunk_id].semantic_score = rank, score
        for rank, (chunk_id, score) in enumerate(keyword, 1):
            if chunk_id in hits:
                hits[chunk_id].keyword_rank, hits[chunk_id].keyword_score = rank, score
        ordered = [hits[i] for i in best if i in hits]

        started = time.perf_counter()
        scores = await self.reranker.score(
            query,
            [" ".join(p for p in (h.document_title, h.heading, h.content) if p) for h in ordered],
        )
        STAGES.labels("rerank").observe(time.perf_counter() - started)
        for hit, score in zip(ordered, scores, strict=True):
            hit.fused_score, hit.rerank_score = fused[hit.chunk_id], score
        ordered.sort(key=lambda h: (-(h.rerank_score or 0), str(h.chunk_id)))
        self._select(ordered)
        return ordered

    def _select(self, hits: list[Hit]) -> None:
        seen: set[str] = set()
        count, tokens = 0, 0
        for hit in hits:
            text = " ".join(hit.content.lower().split())
            size = count_tokens(hit.content)
            if (
                (
                    (hit.rerank_score or 0) < self.reranker.threshold
                    and (hit.semantic_score or 0) < self.embeddings.strong_match
                )
                or count >= MAX_SOURCES
                or tokens + size > MAX_CONTEXT_TOKENS
                or text in seen
            ):
                continue
            hit.selected = True
            seen.add(text)
            count, tokens = count + 1, tokens + size
