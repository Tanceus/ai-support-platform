"""Structured logs. Only allowlisted fields are written, so personal data cannot slip in."""

import logging
import traceback
from typing import Any

import structlog
from structlog.typing import EventDict

from app.core.context import correlation_id

ALLOWED = {
    "event", "level", "timestamp", "correlation_id", "method", "route", "status", "duration_ms",
    "error_type", "error_code", "tenant_id", "user_id", "conversation_id", "turn_id", "document_id",
    "version_id", "job_id", "job_kind", "attempt", "tool", "provider", "model", "adapter",
    "operation", "reason", "count", "where", "ticket_id", "approval_id", "stage", "state",
}  # fmt: skip


def _add_correlation(_: Any, __: str, event: EventDict) -> EventDict:
    if (cid := correlation_id.get()) is not None:
        event["correlation_id"] = str(cid)
    return event


def _exception_location(_: Any, __: str, event: EventDict) -> EventDict:
    """Keep where an error happened but not its message, which can contain user input."""
    import sys

    exc = sys.exc_info()[1]
    if event.pop("exc_info", None) and exc is not None:
        event.setdefault("error_type", type(exc).__name__)
        frames = traceback.extract_tb(exc.__traceback__)[-4:]
        event["where"] = [f"{f.filename.replace(chr(92), '/')}:{f.lineno}" for f in frames]
    return event


def _allowlist(_: Any, __: str, event: EventDict) -> EventDict:
    dropped = sorted(event.keys() - ALLOWED)
    clean = {k: v for k, v in event.items() if k in ALLOWED}
    if dropped:
        clean["reason"] = clean.get("reason", f"dropped fields: {', '.join(dropped)}")
    return clean


def configure_logging(level: str) -> None:
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _add_correlation,
            _exception_location,
            _allowlist,
            structlog.processors.JSONRenderer(default=str),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelNamesMapping()[level]),
        cache_logger_on_first_use=False,
    )
    # Access logs contain full URLs, and httpx logs outgoing ones.
    for noisy in ("uvicorn.access", "httpx", "httpcore"):
        logging.getLogger(noisy).disabled = True
