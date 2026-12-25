import hashlib
import re
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import structlog

from app.adapters.models import EmbeddingModel
from app.adapters.storage import ObjectStorage
from app.core.db import Database, Db, Row
from app.core.errors import AppError, not_found
from app.modules.audit import service as audit
from app.modules.identity.service import Principal
from app.modules.knowledge.chunking import SUSPICIOUS, chunk_blocks
from app.modules.knowledge.parsing import (
    MAX_BYTES,
    MEDIA_TYPES,
    ParseError,
    detect_kind,
    parse_isolated,
)
from app.modules.tenancy.service import IN_SCOPE, require_workspace, scope
from app.worker.queue import BACKGROUND, Job, JobRejected, enqueue

log = structlog.get_logger()

LIST_SQL = f"""
  SELECT d.id, d.workspace_id, d.title, d.category, d.visibility, d.created_at,
         v.version_no, v.file_name, v.size_bytes, v.chunk_count, v.ready_at,
         l.version_no AS latest_version_no, l.status AS latest_status,
         l.failure_code, l.failure_detail, l.metadata
  FROM documents d
  LEFT JOIN document_versions v ON v.id = d.current_version_id
  JOIN LATERAL (SELECT * FROM document_versions x WHERE x.document_id = d.id
                ORDER BY x.version_no DESC LIMIT 1) l ON true
  WHERE d.deleted_at IS NULL AND {IN_SCOPE.format(column="d.workspace_id")}
    AND (CAST(:workspace AS uuid) IS NULL OR d.workspace_id = :workspace)
    AND (CAST(:category AS text) IS NULL OR d.category = :category)
    AND (CAST(:visibility AS text) IS NULL OR d.visibility = :visibility)
    AND (CAST(:status AS text) IS NULL OR l.status = :status)
    AND (CAST(:doc AS uuid) IS NULL OR d.id = :doc)"""  # noqa: S608
NO_FILTERS = {"workspace": None, "category": None, "visibility": None, "status": None, "doc": None}


def safe_name(name: str) -> str:
    base = re.split(r"[\\/]", name)[-1]
    return re.sub(r"[^\w.\- ()]", "_", base)[-150:] or "document"


class KnowledgeService:
    def __init__(
        self, database: Database, storage: ObjectStorage, embeddings: EmbeddingModel
    ) -> None:
        self.database, self.storage, self.embeddings = database, storage, embeddings

    async def get(self, db: Db, principal: Principal, document_id: UUID) -> Row:
        row = await db.one(LIST_SQL, **{**NO_FILTERS, "doc": document_id}, **scope(principal))
        if row is None:
            raise not_found("Document")
        return row

    async def _add_version(self, db: Db, document_id: UUID, name: str, data: bytes) -> Row:
        if len(data) > MAX_BYTES:
            raise AppError(413, "too_large", "The file is larger than 20 MB")
        try:
            kind = detect_kind(name, data)
        except ParseError as exc:
            raise AppError(415, exc.code, "This file cannot be used", exc.detail) from exc
        key = f"{db.tenant_id}/{document_id}/{uuid4()}"
        await self.storage.put(key, data)
        return await self._queue_version(
            db,
            document_id,
            file_name=safe_name(name),
            media_type=MEDIA_TYPES[kind],
            size_bytes=len(data),
            sha256=hashlib.sha256(data).digest(),
            storage_key=key,
        )

    async def _queue_version(self, db: Db, document_id: UUID, **values: Any) -> Row:
        await db.one("SELECT id FROM documents WHERE id = :d FOR UPDATE", d=document_id)
        number = await db.val(
            "SELECT coalesce(max(version_no), 0) + 1 FROM document_versions WHERE document_id = :d",
            d=document_id,
        )
        version = await db.insert(
            "document_versions", document_id=document_id, version_no=number, **values
        )
        await enqueue(
            db,
            "ingest_document",
            {"version_id": version["id"]},
            dedupe_key=str(version["id"]),
            priority=BACKGROUND,
            max_attempts=4,
        )
        return version

    async def upload(
        self,
        db: Db,
        by: Principal,
        workspace_id: UUID,
        title: str,
        category: str,
        visibility: str,
        name: str,
        data: bytes,
    ) -> Row:
        await require_workspace(db, by, workspace_id)
        document = await db.insert(
            "documents",
            workspace_id=workspace_id,
            title=title,
            category=category,
            visibility=visibility,
            created_by=by.user_id,
        )
        await self._add_version(db, document["id"], name, data)
        await audit.record(
            db,
            "document.uploaded",
            "document",
            document["id"],
            actor_id=by.user_id,
            visibility=visibility,
        )
        return await self.get(db, by, document["id"])

    async def new_version(
        self, db: Db, by: Principal, document_id: UUID, name: str, data: bytes
    ) -> Row:
        await self.get(db, by, document_id)
        version = await self._add_version(db, document_id, name, data)
        await audit.record(
            db,
            "document.version_uploaded",
            "document",
            document_id,
            actor_id=by.user_id,
            version=version["version_no"],
        )
        return await self.get(db, by, document_id)

    async def update(
        self, db: Db, by: Principal, document_id: UUID, changes: dict[str, Any]
    ) -> Row:
        before = await self.get(db, by, document_id)
        merged = {k: changes.get(k, before[k]) for k in ("title", "category", "visibility")}
        await db.run(
            """UPDATE documents SET title = :title, category = :category, visibility = :visibility
               WHERE id = :d""",
            d=document_id,
            **merged,
        )
        changed = {k: {"from": before[k], "to": v} for k, v in merged.items() if before[k] != v}
        await audit.record(
            db, "document.updated", "document", document_id, actor_id=by.user_id, changes=changed
        )
        return await self.get(db, by, document_id)

    async def delete(self, db: Db, by: Principal, document_id: UUID) -> None:
        await self.get(db, by, document_id)
        await db.run("UPDATE documents SET deleted_at = now() WHERE id = :d", d=document_id)
        await enqueue(
            db,
            "purge_document",
            {"document_id": document_id},
            dedupe_key=str(document_id),
            priority=BACKGROUND,
        )
        await audit.record(db, "document.deleted", "document", document_id, actor_id=by.user_id)

    async def reindex(self, db: Db, by: Principal, document_ids: list[UUID]) -> int:
        """Build a new version from the same file, so the current one stays live meanwhile."""
        for document_id in document_ids:
            latest = await db.one(
                """SELECT file_name, media_type, size_bytes, sha256, storage_key
                   FROM document_versions WHERE document_id = :d
                   ORDER BY version_no DESC LIMIT 1""",
                d=document_id,
            )
            if latest:
                await self._queue_version(db, document_id, **latest)
                await audit.record(
                    db, "document.reindexed", "document", document_id, actor_id=by.user_id
                )
        return len(document_ids)

    # ------------------------------------------------------------ jobs
    async def _stage(self, tenant: UUID, version: UUID, status: str) -> None:
        async with self.database.tenant_tx(tenant) as db:
            await db.run(
                """UPDATE document_versions SET status = :s, failure_code = NULL,
                          failure_detail = NULL WHERE id = :v""",
                s=status,
                v=version,
            )

    async def _fail(self, tenant: UUID, version: UUID, code: str, detail: str) -> None:
        async with self.database.tenant_tx(tenant) as db:
            await db.run(
                """UPDATE document_versions SET status = 'failed', failure_code = :c,
                          failure_detail = :d WHERE id = :v
                     AND status NOT IN ('ready', 'failed')""",
                c=code,
                d=detail,
                v=version,
            )

    async def ingest(self, job: Job) -> None:
        tenant, version_id = job.tenant_id, UUID(job.payload["version_id"])
        async with self.database.tenant_tx(tenant) as db:
            version = await db.one(
                """SELECT v.*, d.title, d.deleted_at FROM document_versions v
                   JOIN documents d ON d.id = v.document_id WHERE v.id = :v""",
                v=version_id,
            )
        if version is None or version["deleted_at"] or version["status"] == "ready":
            return
        kind = next(k for k, m in MEDIA_TYPES.items() if m == version["media_type"])
        await self._stage(tenant, version_id, "extracting")
        data = await self.storage.get(version["storage_key"])
        try:
            blocks = await parse_isolated(kind, data)
        except ParseError as exc:
            await self._fail(tenant, version_id, exc.code, exc.detail)
            raise JobRejected(exc.code) from exc

        await self._stage(tenant, version_id, "chunking")
        chunks = chunk_blocks(blocks)
        flagged = sum(1 for c in chunks if SUSPICIOUS.search(c.content))

        await self._stage(tenant, version_id, "embedding")
        # Title and headings give a short passage the context it needs to be found.
        texts = [
            "\n".join(p for p in (version["title"], c.heading, c.content) if p) for c in chunks
        ]
        vectors = await self.embeddings.embed(texts)

        async with self.database.tenant_tx(tenant) as db:
            live = await db.one(
                """SELECT d.deleted_at, cur.version_no AS current_no FROM documents d
                   LEFT JOIN document_versions cur ON cur.id = d.current_version_id
                   WHERE d.id = :d FOR UPDATE OF d""",
                d=version["document_id"],
            )
            if live is None or live["deleted_at"]:
                return
            # A retry may have written some of these already.
            await db.run("DELETE FROM chunks WHERE version_id = :v", v=version_id)
            ids = [uuid4() for _ in chunks]
            await db.conn.exec_driver_sql(
                """INSERT INTO chunks (id, tenant_id, version_id, ordinal, heading_path, page,
                                       content, token_count)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8)""",
                [
                    (i, tenant, version_id, n, c.heading, c.page, c.content, c.tokens)
                    for n, (i, c) in enumerate(zip(ids, chunks, strict=True))
                ],
            )
            await db.conn.exec_driver_sql(
                """INSERT INTO chunk_embeddings (tenant_id, chunk_id, model, embedding)
                   VALUES ($1, $2, $3, CAST($4::text AS vector))""",
                [
                    (tenant, i, self.embeddings.name, str(v))
                    for i, v in zip(ids, vectors, strict=True)
                ],
            )
            await db.run(
                """UPDATE document_versions SET status = 'ready', ready_at = :now,
                          chunk_count = :n, metadata = CAST(:m AS jsonb) WHERE id = :v""",
                now=datetime.now(UTC),
                n=len(chunks),
                m={
                    "pages": max((b.page or 0 for b in blocks), default=0) or None,
                    "characters": sum(len(b.text) for b in blocks),
                    "flagged_chunks": flagged,
                    "embedding_model": self.embeddings.name,
                },
                v=version_id,
            )
            # Two uploads can finish out of order. The newest one wins.
            if live["current_no"] is None or version["version_no"] > live["current_no"]:
                await db.run(
                    "UPDATE documents SET current_version_id = :v WHERE id = :d",
                    v=version_id,
                    d=version["document_id"],
                )
            await audit.record(
                db,
                "document.indexed",
                "document",
                version["document_id"],
                actor_type="system",
                version=version["version_no"],
                chunks=len(chunks),
                flagged_chunks=flagged,
            )

    async def ingest_dead(self, job: Job) -> None:
        await self._fail(
            job.tenant_id,
            UUID(job.payload["version_id"]),
            "processing_failed",
            "Processing failed several times. Try uploading the file again.",
        )

    async def purge(self, job: Job) -> None:
        document_id = UUID(job.payload["document_id"])
        async with self.database.tenant_tx(job.tenant_id) as db:
            keys = await db.all(
                """SELECT DISTINCT v.storage_key FROM document_versions v
                   JOIN documents d ON d.id = v.document_id
                   WHERE d.id = :d AND d.deleted_at IS NOT NULL""",
                d=document_id,
            )
        for row in keys:
            await self.storage.delete(row["storage_key"])
        async with self.database.tenant_tx(job.tenant_id) as db:
            await db.run(
                "DELETE FROM documents WHERE id = :d AND deleted_at IS NOT NULL", d=document_id
            )
