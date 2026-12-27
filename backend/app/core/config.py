from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEV_SECRET = "development-only-secret-not-for-production"  # noqa: S105


FREE_PLANS = ("groq", "gemini")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="APP_", env_file=".env", extra="ignore")

    environment: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"

    # Each process connects with the least-privileged role that can do its work.
    db_host: str = "127.0.0.1"
    db_port: int = 25432
    db_name: str = "support"
    db_ssl: bool = False
    db_owner: str = "postgres"
    db_owner_password: str = "dev-owner"  # noqa: S105
    db_app_password: str = "dev-app"  # noqa: S105
    db_worker_password: str = "dev-worker"  # noqa: S105
    db_platform_password: str = "dev-platform"  # noqa: S105
    db_pool_size: int = 20

    redis_url: str = "redis://127.0.0.1:26379/0"

    s3_endpoint: str = "http://127.0.0.1:28333"
    s3_bucket: str = "documents"
    s3_region: str = "us-east-1"
    s3_access_key: str = "dev-access-key"
    s3_secret_key: str = "dev-secret-key"  # noqa: S105

    # "local" runs ONNX models on the CPU; "fake" is deterministic and for tests only.
    retrieval_models: Literal["local", "fake"] = "local"
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    rerank_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    # Measured, see evals/reports/retrieval.json: unrelated questions score below 0.001 and 0.65.
    rerank_threshold: float = 0.001
    semantic_threshold: float = 0.66
    model_cache: str | None = None

    # The mock is deterministic and needs no account. "claude" reads ANTHROPIC_API_KEY.
    # "groq" and "gemini" are free plans with low limits, for tests with invented data only.
    llm_provider: Literal["mock", "claude", "groq", "gemini"] = "mock"
    llm_agent_model: str = "claude-opus-5-6"
    llm_verify_model: str = "claude-opus-5-6"
    llm_summary_model: str = "claude-opus-5-6"
    groq_api_key: SecretStr = Field(SecretStr(""), validation_alias="GROQ_API_KEY")
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_model: str = "openai/gpt-oss-120b"
    gemini_api_key: SecretStr = Field(SecretStr(""), validation_alias="GEMINI_API_KEY")
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_requests_per_minute: int = 12  # the free tier allows 15
    # A longer wait for the rate limit goes back to the job queue instead of blocking the turn.
    llm_max_wait_s: float = 20
    llm_effort: Literal["low", "medium", "high"] = "medium"
    llm_timeout_s: float = 30
    turn_timeout_s: float = 60
    mock_llm_delay_s: float = 0  # load tests set this to imitate a real model's response time

    # Enterprise systems. Hosts are fixed here, so no request or document can change them.
    enterprise_url: str = "http://127.0.0.1:28400"
    enterprise_api_key: str = "dev-simulator-key"
    enterprise_timeout_s: float = 2.5

    # "kid:secret" pairs, comma separated. The first signs; all verify.
    jwt_keys: str = f"dev:{DEV_SECRET}"
    access_token_minutes: int = 15
    refresh_token_days: int = 14
    cookie_secure: bool = True
    allowed_origins: list[str] = ["http://localhost:8088", "http://localhost:5173"]
    trusted_proxy_hops: int = 1

    # Published evaluation reports, shown in the analytics.
    reports_dir: str = str(Path(__file__).parents[3] / "evals" / "reports")

    # A turn mostly waits for the model, so one worker can run many at the same time.
    chat_slots: int = 20
    background_slots: int = 2
    worker_metrics_port: int = 9101

    def dsn(self, user: str, password: str) -> str:
        from sqlalchemy import URL

        return URL.create(
            "postgresql+asyncpg", user, password, self.db_host, self.db_port, self.db_name
        ).render_as_string(hide_password=False)

    @property
    def owner_database_url(self) -> str:
        return self.dsn(self.db_owner, self.db_owner_password)

    @property
    def signing_keys(self) -> dict[str, str]:
        return dict(pair.split(":", 1) for pair in self.jwt_keys.split(","))

    @model_validator(mode="after")
    def refuse_unsafe_production(self) -> "Settings":
        if self.environment != "production":
            return self
        # Only the migration step gets the owner password. Elsewhere it is empty.
        passwords = [
            *filter(None, [self.db_owner_password]),
            self.db_app_password,
            self.db_worker_password,
            self.db_platform_password,
        ]
        if any(p.startswith("dev-") or len(p) < 16 for p in passwords):
            raise ValueError("Set strong database passwords in production.")
        if any(DEV_SECRET in k or len(k) < 32 for k in self.signing_keys.values()):
            raise ValueError("Set APP_JWT_KEYS to secrets of at least 32 characters in production.")
        if self.enterprise_api_key.startswith("dev-"):
            raise ValueError("Set APP_ENTERPRISE_API_KEY in production.")
        if self.s3_secret_key.startswith("dev-"):
            raise ValueError("Set object storage credentials in production.")
        if self.llm_provider in FREE_PLANS:
            raise ValueError("The free plan is for tests with invented data, not for production.")
        if self.retrieval_models == "fake":
            raise ValueError("Fake retrieval models are for tests only.")
        if not self.cookie_secure:
            raise ValueError("Secure cookies are required in production.")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
