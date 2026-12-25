import hashlib
from typing import Annotated, Any, Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Form, Response, UploadFile
from pydantic import Field

from app.api.deps import Ctx, Page, require
from app.api.idempotency import IdempotencyKey, once
from app.api.v1.auth import Strict
from app.core.db import paginate
from app.core.errors import AppError, not_found
from app.core.permissions import Perm
from app.modules.knowledge.parsing import MAX_BYTES
from app.modules.knowledge.service import LIST_SQL, NO_FILTERS
from app.modules.tenancy.service import require_workspace, scope

router = APIRouter()
Viewer = Annotated[Ctx, require(Perm.KNOWLEDGE_VIEW)]
Manager = Annotated[Ctx, require(Perm.KNOWLEDGE_MANAGE)]
Admin = Annotated[Ctx, require(Perm.ORG_MANAGE)]
Category = Literal["general", "shipping", "returns", "refunds", "subscription", "product"]
Visibility = Literal["public", "internal"]
Status = Literal["queued", "extracting", "chunking", "embedding", "ready", "failed"]


class DocumentPatch(Strict):
    title: str | None = Field(None, min_length=1, max_length=200)
    category: Category | None = None
    visibility: Visibility | None = None


class SearchIn(Strict):
    query: str = Field(min_length=2, max_length=500)
    workspace_id: UUID
    category: Category | None = None
    as_customer: bool = True


async def read_file(file: UploadFile) -> bytes:
    data = await file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise AppError(413, "too_large", "The file is larger than 20 MB")
    return data


@router.get("/documents")
async def documents(
    ctx: Viewer,
    page: Page,
    workspace_id: UUID | None = None,
    category: Category | None = None,
    visibility: Visibility | None = None,
    status: Status | None = None,
) -> dict[str, Any]:
    filters: dict[str, Any] = {
        **NO_FILTERS,
        "workspace": workspace_id,
        "category": category,
        "visibility": visibility,
        "status": status,
    }
    return await paginate(
        ctx.db, LIST_SQL, page.limit, page.cursor, **filters, **scope(ctx.principal)
    )


@router.post("/documents", status_code=202)
async def upload(
    ctx: Manager,
    file: UploadFile,
    workspace_id: Annotated[UUID, Form()],
    title: Annotated[str, Form(min_length=1, max_length=200)],
    category: Annotated[Category, Form()] = "general",
    visibility: Annotated[Visibility, Form()] = "internal",
    idempotency_key: IdempotencyKey = None,
) -> Any:
    await ctx.app.limiter.hit("upload", str(ctx.principal.tenant_id), 60, 3600)
    data = await read_file(file)
    name = file.filename or ""
    fingerprint = repr((workspace_id, title, category, visibility, name)).encode()
    return await once(
        ctx,
        idempotency_key,
        fingerprint + hashlib.sha256(data).digest(),
        lambda: ctx.app.knowledge.upload(
            ctx.db, ctx.principal, workspace_id, title.strip(), category, visibility, name, data
        ),
    )


@router.get("/documents/{document_id}")
async def document(document_id: UUID, ctx: Viewer) -> dict[str, Any]:
    row = await ctx.app.knowledge.get(ctx.db, ctx.principal, document_id)
    row["versions"] = await ctx.db.all(
        """SELECT version_no, file_name, media_type, size_bytes, status, failure_code,
                  failure_detail, chunk_count, metadata, created_at, ready_at
           FROM document_versions WHERE document_id = :d ORDER BY version_no DESC""",
        d=document_id,
    )
    return row


@router.patch("/documents/{document_id}")
async def patch_document(document_id: UUID, body: DocumentPatch, ctx: Manager) -> dict[str, Any]:
    changes = body.model_dump(exclude_none=True)
    return await ctx.app.knowledge.update(ctx.db, ctx.principal, document_id, changes)


@router.delete("/documents/{document_id}", status_code=204)
async def delete_document(document_id: UUID, ctx: Manager) -> None:
    await ctx.app.knowledge.delete(ctx.db, ctx.principal, document_id)


@router.post("/documents/{document_id}/versions", status_code=202)
async def new_version(
    document_id: UUID, ctx: Manager, file: UploadFile, idempotency_key: IdempotencyKey = None
) -> Any:
    await ctx.app.limiter.hit("upload", str(ctx.principal.tenant_id), 60, 3600)
    data = await read_file(file)
    return await once(
        ctx,
        idempotency_key,
        str(document_id).encode() + hashlib.sha256(data).digest(),
        lambda: ctx.app.knowledge.new_version(
            ctx.db, ctx.principal, document_id, file.filename or "", data
        ),
    )


@router.post("/documents/{document_id}/reindex", status_code=202)
async def reindex(document_id: UUID, ctx: Manager) -> dict[str, int]:
    await ctx.app.knowledge.get(ctx.db, ctx.principal, document_id)
    return {"queued": await ctx.app.knowledge.reindex(ctx.db, ctx.principal, [document_id])}


@router.post("/workspaces/{workspace_id}/reindex", status_code=202)
async def reindex_workspace(workspace_id: UUID, ctx: Admin) -> dict[str, int]:
    await require_workspace(ctx.db, ctx.principal, workspace_id)
    rows = await ctx.db.all(
        "SELECT id FROM documents WHERE workspace_id = :w AND deleted_at IS NULL", w=workspace_id
    )
    ids = [r["id"] for r in rows]
    return {"queued": await ctx.app.knowledge.reindex(ctx.db, ctx.principal, ids)}


@router.get("/documents/{document_id}/versions/{version_no}/content")
async def download(document_id: UUID, version_no: int, ctx: Viewer) -> Response:
    await ctx.app.knowledge.get(ctx.db, ctx.principal, document_id)
    version = await ctx.db.one(
        """SELECT file_name, storage_key FROM document_versions
           WHERE document_id = :d AND version_no = :n""",
        d=document_id,
        n=version_no,
    )
    if version is None:
        raise not_found("Version")
    # Always a download with a neutral type, so an uploaded page can never run in a browser.
    return Response(
        await ctx.app.storage.get(version["storage_key"]),
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(version['file_name'])}",
            "Cache-Control": "private, no-store",
        },
    )


@router.post("/knowledge/search")
async def search(body: SearchIn, ctx: Viewer) -> dict[str, Any]:
    await require_workspace(ctx.db, ctx.principal, body.workspace_id)
    hits = await ctx.app.retrieval.search(
        ctx.db,
        body.query,
        body.workspace_id,
        internal=not body.as_customer,
        category=body.category,
    )
    return {"items": [h.as_dict() for h in hits], "threshold": ctx.app.retrieval.reranker.threshold}
