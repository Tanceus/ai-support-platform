"""The one place where concrete implementations are chosen."""

from redis.asyncio import Redis

from app.adapters.enterprise import Enterprise, build_enterprise
from app.adapters.llm.base import LLMProvider
from app.adapters.llm.mock import MockProvider
from app.adapters.models import build_models
from app.adapters.storage import S3Storage
from app.api.deps import Container
from app.core.config import Settings
from app.core.db import Database, app_database, platform_database
from app.core.ratelimit import RateLimiter
from app.modules.agent.pipeline import TurnRunner
from app.modules.conversations.events import Events
from app.modules.escalation.approvals import RefundRunner
from app.modules.identity.outbox import Outbox
from app.modules.identity.service import IdentityService
from app.modules.knowledge.service import KnowledgeService
from app.modules.retrieval.service import RetrievalService
from app.modules.ticketing.service import TicketSync
from app.modules.tools.catalog import Catalog
from app.modules.tools.executor import ToolExecutor


def build_llm(settings: Settings) -> LLMProvider:
    if settings.llm_provider == "mock":
        return MockProvider(settings.mock_llm_delay_s)
    if settings.llm_provider == "groq":
        from app.adapters.llm.openai_compatible import OpenAICompatibleProvider

        return OpenAICompatibleProvider(
            "groq",
            settings.groq_base_url,
            settings.groq_api_key,
            settings.groq_model,
            effort=settings.llm_effort,
            timeout_s=settings.llm_timeout_s,
            max_wait_s=settings.llm_max_wait_s,
        )
    if settings.llm_provider == "gemini":
        from app.adapters.llm.openai_compatible import OpenAICompatibleProvider

        return OpenAICompatibleProvider(
            "gemini",
            settings.gemini_base_url,
            settings.gemini_api_key,
            settings.gemini_model,
            effort=settings.llm_effort,
            timeout_s=settings.llm_timeout_s,
            max_wait_s=settings.llm_max_wait_s,
            max_output_tokens=8000,  # its thinking counts towards this limit
            per_minute=settings.gemini_requests_per_minute,
        )
    from app.adapters.llm.claude import ClaudeProvider

    return ClaudeProvider(settings)


def build_container(
    settings: Settings, database: Database | None = None, enterprise: Enterprise | None = None
) -> Container:
    # Every open live-update stream holds one Redis connection.
    redis = Redis.from_url(
        settings.redis_url, socket_timeout=2, socket_connect_timeout=2, max_connections=2000
    )
    database = database or app_database(settings)
    storage = S3Storage(settings)
    embeddings, reranker = build_models(settings)
    retrieval = RetrievalService(embeddings, reranker)
    enterprise = enterprise or build_enterprise(settings)
    outbox = Outbox(redis, settings.environment != "production")
    events, llm = Events(redis), build_llm(settings)
    tools = Catalog(database, retrieval, enterprise, outbox).tools()
    return Container(
        settings=settings,
        database=database,
        platform_database=platform_database(settings),
        redis=redis,
        limiter=RateLimiter(redis),
        identity=IdentityService(database, settings, outbox),
        storage=storage,
        knowledge=KnowledgeService(database, storage, embeddings),
        retrieval=retrieval,
        enterprise=enterprise,
        events=events,
        llm=llm,
        turns=TurnRunner(database, llm, ToolExecutor(database, tools), events, settings),
        refunds=RefundRunner(database, enterprise.orders, events),
        ticket_sync=TicketSync(database, enterprise.ticketing),
    )
