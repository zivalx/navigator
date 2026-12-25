from pydantic import Field
from pydantic_settings import BaseSettings
from typing import List


class Settings(BaseSettings):
    """Application settings from environment variables."""

    # App
    app_env: str = "development"
    secret_key: str = "dev-secret-key-change-in-production"
    cors_origins: str = "http://localhost:5173,http://localhost:7070,http://localhost:3000,http://localhost:3002"
    # Level for the `app` package loggers (INFO, DEBUG, WARNING, ...)
    log_level: str = "INFO"
    # false: this process runs no scheduler leader loop (scripts, a laptop on a shared DB)
    scheduler_enabled: bool = True

    # Scheduler cadence (minutes); health thresholds are 3x these
    quote_refresh_interval_minutes: int = Field(15, ge=1)
    alert_evaluation_interval_minutes: int = Field(15, ge=1)
    # Pre-warm of the US + IL movers caches (health threshold is 3x)
    movers_refresh_interval_minutes: int = Field(15, ge=1)

    # Max simultaneous Yahoo chart requests in a multi-symbol quote fetch
    yahoo_max_concurrency: int = Field(8, ge=1)
    yahoo_requests_per_second: float = Field(8.0, gt=0)

    # Longest a quote waits on one non-Yahoo provider (pacing queue included)
    # before the next in the chain is asked
    provider_wait_seconds: float = Field(5.0, gt=0)

    # Comma-separated source names whose failure makes /health/deep `down`
    critical_sources: str = ""

    # Database
    database_url: str = "postgresql://postgres:postgres@localhost:5432/navigator"

    # Redis
    redis_url: str = "redis://localhost:6379/0"

    # API Keys - Market Data
    polygon_api_key: str = ""
    finnhub_api_key: str = ""
    alpha_vantage_api_key: str = ""

    # API Keys - News
    marketaux_api_key: str = ""

    # API Keys - FX
    exchangerate_api_key: str = ""

    # API Keys - AI
    anthropic_api_key: str = ""
    openai_api_key: str = ""

    # Notifications - Telegram (empty = disabled)
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    # Positions export for trender (empty = endpoint disabled, returns 503)
    export_token: str = ""

    # Cache TTL (seconds)
    quote_cache_ttl: int = 60
    news_cache_ttl: int = 900
    fx_cache_ttl: int = 3600
    indicators_cache_ttl: int = 900

    @property
    def cors_origins_list(self) -> List[str]:
        return [origin.strip() for origin in self.cors_origins.split(",")]

    @property
    def critical_sources_set(self) -> set[str]:
        return {name.strip() for name in self.critical_sources.split(",") if name.strip()}

    class Config:
        env_file = ".env"
        case_sensitive = False


_DEFAULT_SECRET_KEY = "dev-secret-key-change-in-production"

settings = Settings()

# Fail fast rather than silently shipping the world-known default secret to
# production (where it would undermine any signing/session/token that later
# relies on it).
if settings.app_env.lower() == "production" and settings.secret_key == _DEFAULT_SECRET_KEY:
    raise RuntimeError(
        "SECRET_KEY must be set to a non-default value when APP_ENV=production"
    )
