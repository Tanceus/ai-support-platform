from contextvars import ContextVar
from uuid import UUID, uuid4

correlation_id: ContextVar[UUID | None] = ContextVar("correlation_id", default=None)


def current_correlation_id() -> UUID:
    value = correlation_id.get()
    if value is None:
        value = uuid4()
        correlation_id.set(value)
    return value
