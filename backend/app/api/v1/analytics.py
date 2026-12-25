import csv
import io
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response

from app.api.deps import Ctx, require
from app.core.errors import invalid
from app.core.permissions import Perm
from app.modules.analytics import service

router = APIRouter()
Viewer = Annotated[Ctx, require(Perm.ANALYTICS_VIEW)]
Report = Literal["operations", "ai", "business"]
Origin = Literal["live", "seed"]


def _period(
    since: Annotated[date | None, Query(alias="from")] = None,
    until: Annotated[date | None, Query(alias="to")] = None,
    workspace_id: UUID | None = None,
    origin: Origin = "live",
) -> service.Period:
    until = until or datetime.now(UTC).date()
    since = since or until - timedelta(days=29)
    if not 0 <= (until - since).days <= 366:
        raise invalid("invalid_period", "Choose a period of at most one year")
    return service.Period(since, until, workspace_id, origin)


Period = Annotated[service.Period, Depends(_period)]


async def _report(ctx: Ctx, report: Report, period: service.Period) -> dict[str, Any]:
    data = await service.REPORTS[report](ctx.db, ctx.principal, period)
    return {
        "report": report,
        "from": period.since,
        "to": period.until,
        "origin": period.origin,
        **data,
    }


@router.get("/analytics/export")
async def export(ctx: Viewer, period: Period, report: Report) -> Response:
    data = await _report(ctx, report, period)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["metric", "value", "unit", "kind", "sample_size", "from", "to", "origin"])
    for m in data["metrics"]:
        writer.writerow(
            [m["label"], "" if m["value"] is None else m["value"], m["unit"], m["kind"],
             m["sample_size"], period.since, period.until, period.origin]
        )  # fmt: skip
    name = f"{report}-{period.since}-{period.until}.csv"
    return Response(
        out.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.get("/analytics/evaluations")
async def evaluations(ctx: Viewer) -> dict[str, Any]:
    """Offline test results of this product version. They are the same for every organization."""
    folder = Path(ctx.app.settings.reports_dir)
    found = {}
    for name in ("retrieval", "rag", "performance"):
        path = folder / f"{name}.json"
        if path.is_file():
            found[name] = json.loads(path.read_text("utf-8"))
    return found


@router.get("/analytics/{report}")
async def analytics(report: Report, ctx: Viewer, period: Period) -> dict[str, Any]:
    return await _report(ctx, report, period)
