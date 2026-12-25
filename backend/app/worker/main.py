"""Worker process: python -m app.worker.main"""

import asyncio

from prometheus_client import start_http_server

from app.adapters.storage import S3Storage
from app.api.deps import Container
from app.container import build_container
from app.core.config import get_settings
from app.core.db import worker_database
from app.core.logging import configure_logging
from app.worker.maintenance import Maintenance
from app.worker.runner import Runner


def build_runner(c: Container) -> Runner:
    maintenance = Maintenance(c.database)
    return Runner(
        c.database,
        handlers={
            "ingest_document": c.knowledge.ingest,
            "purge_document": c.knowledge.purge,
            "agent_turn": c.turns.run,
            "summarize": c.turns.summarize,
            "execute_refund": c.refunds.run,
            "sync_ticket": c.ticket_sync.run,
            "close_conversations": maintenance.close_conversations,
            "expire_approvals": maintenance.expire_approvals,
            "apply_retention": maintenance.apply_retention,
        },
        on_dead={
            "ingest_document": c.knowledge.ingest_dead,
            "agent_turn": c.turns.dead,
            "execute_refund": c.refunds.dead,
            "sync_ticket": c.ticket_sync.dead,
        },
        schedule=maintenance.schedule,
    )


async def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    container = build_container(settings, worker_database(settings))
    if isinstance(container.storage, S3Storage) and settings.environment != "production":
        await container.storage.ensure_bucket()
    await container.retrieval.warm_up()
    # The metrics port opens last: it tells others that this worker is ready.
    start_http_server(settings.worker_metrics_port)
    await build_runner(container).serve(settings.chat_slots, settings.background_slots)


if __name__ == "__main__":
    asyncio.run(main())
