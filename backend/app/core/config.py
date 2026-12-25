from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(hide_input_in_errors=True, frozen=True)

    postgres_host: str = Field(default="127.0.0.1", min_length=1)
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    postgres_db: str = Field(default="tomato_live", min_length=1)
    postgres_user: str = Field(default="tomato_live", min_length=1)
    postgres_password: SecretStr = Field(min_length=1)
    postgres_pool_size: int = Field(default=5, ge=1, le=32)
    postgres_max_overflow: int = Field(default=10, ge=0, le=32)
    postgres_pool_timeout_seconds: float = Field(default=30, gt=0, le=60)
    redis_host: str = Field(default="127.0.0.1", min_length=1)
    redis_port: int = Field(default=6379, ge=1, le=65535)
    redis_password: SecretStr | None = None
    readiness_timeout_seconds: float = Field(default=2.0, gt=0, le=10)
    release_revision: str = Field(default="development", pattern=r"^(development|[0-9a-f]{40})$")
    cors_origins: tuple[str, ...] = ()
    jwt_secret: SecretStr | None = Field(default=None, min_length=32)
    jwt_issuer: str = Field(default="tomato-live", min_length=1, max_length=255)
    jwt_audience: str = Field(default="tomato-live-api", min_length=1, max_length=255)
    access_token_ttl_minutes: int = Field(default=60, ge=1, le=1440)
    eval_token_ttl_minutes: int = Field(default=720, ge=1, le=1440)
    payment_webhook_secret: SecretStr | None = None
    payment_webhook_tolerance_seconds: int = Field(default=300, ge=1, le=3600)
    dispatch_worker_concurrency: int = Field(default=4, ge=1, le=16)
    dispatch_claim_batch_size: int = Field(default=4, ge=1, le=32)
    dispatch_idle_seconds: float = Field(default=0.25, ge=0.05, le=10)
    dispatch_lease_seconds: float = Field(default=20, ge=1, le=120)
    dispatch_radius_meters: float = Field(default=5000, gt=0, le=100_000)
    dispatch_retry_seconds: float = Field(default=2, ge=0.5, le=60)
    dispatch_offer_cooldown_seconds: float = Field(default=10, ge=1, le=120)
    enable_rate_limiting: bool = True
    rate_limit_namespace: str = Field(
        default="tomato:ratelimit:v1", pattern=r"^[a-zA-Z0-9:_-]{1,80}$"
    )
    rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)
    rate_limit_timeout_seconds: float = Field(default=0.15, ge=0.01, le=2)
    rate_limit_location: int = Field(default=120, ge=1, le=100000)
    rate_limit_offers: int = Field(default=240, ge=1, le=100000)
    rate_limit_accept: int = Field(default=60, ge=1, le=100000)
    rate_limit_create: int = Field(default=120, ge=1, le=100000)
    rate_limit_status: int = Field(default=240, ge=1, le=100000)
    rate_limit_read: int = Field(default=600, ge=1, le=100000)
    rate_limit_track: int = Field(default=60, ge=1, le=100000)
    rate_limit_login: int = Field(default=10, ge=1, le=100000)
    rate_limit_eval: int = Field(default=20, ge=1, le=100000)
    rate_limit_support: int = Field(default=10, ge=1, le=1000)
    support_provider: Literal["disabled", "openai_compatible"] = "disabled"
    support_model: str = "llama-3.3-70b-versatile"
    support_api_key: SecretStr | None = None
    support_base_url: str = "https://api.groq.com/openai/v1"
    support_timeout_seconds: float = Field(default=8, gt=0, le=30)
    support_max_tool_calls: int = Field(default=5, ge=1, le=10)
    support_concurrency: int = Field(default=2, ge=1, le=16)
    support_dispatch_delay_seconds: int = Field(default=120, ge=30, le=3600)
    rate_limit_payment: int = Field(default=6000, ge=1, le=100000)
    enable_surge_dispatch: bool = True
    surge_max_radius_meters: float = Field(default=10000, gt=0, le=100000)
    enable_route_batching: bool = True
    batch_max_delay_seconds: int = Field(default=180, ge=0, le=1800)
    batch_max_eta_increase: float = Field(default=0.25, ge=0, le=1)
    batch_min_saving_meters: float = Field(default=50, gt=0, le=10000)
    tracking_reconcile_seconds: float = Field(default=5, ge=0.25, le=30)
    tracking_heartbeat_seconds: float = Field(default=15, ge=0.25, le=60)
    tracking_send_timeout_seconds: float = Field(default=5, ge=0.25, le=30)
    tracking_max_streams: int = Field(default=256, ge=1, le=5000)
    tracking_read_concurrency: int = Field(default=4, ge=1, le=10)
    tracking_replay_limit: int = Field(default=100, ge=1, le=1000)
    tracking_speed_kmh: float = Field(default=20, ge=3, le=100)
    tracking_road_multiplier: float = Field(default=1.25, ge=1, le=4)
    tracking_pickup_seconds: int = Field(default=120, ge=0, le=1800)
    realtime_publish_timeout_seconds: float = Field(default=0.25, ge=0.05, le=2)
    outbox_batch_size: int = Field(default=32, ge=1, le=128)
    outbox_idle_seconds: float = Field(default=0.25, ge=0.05, le=10)
    enable_eval_actors: bool = False
    eval_max_riders: int = Field(default=1000, ge=1, le=5000)
    eval_max_restaurants: int = Field(default=100, ge=1, le=5000)
    eval_max_customers: int = Field(default=1000, ge=1, le=5000)
    eval_max_capacity: int = Field(default=20, ge=1, le=1000)

    @field_validator("support_base_url")
    @classmethod
    def validate_support_base_url(cls, value: str) -> str:
        url = urlsplit(value)
        local_http = url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"}
        if (
            (url.scheme != "https" and not local_http)
            or not url.hostname
            or url.username is not None
            or url.password is not None
            or url.query
            or url.fragment
            or any(character.isspace() for character in value)
        ):
            raise ValueError("Support provider requires an HTTPS URL or loopback HTTP")
        _ = url.port
        return value.rstrip("/")

    @field_validator("cors_origins")
    @classmethod
    def validate_origins(cls, origins: tuple[str, ...]) -> tuple[str, ...]:
        for origin in origins:
            url = urlsplit(origin)
            if (
                url.scheme not in {"http", "https"}
                or url.hostname is None
                or url.username is not None
                or url.path
                or url.query
                or url.fragment
                or origin != f"{url.scheme}://{url.netloc}"
                or any(character.isspace() for character in origin)
                or "*" in origin
            ):
                raise ValueError("CORS origins must be explicit HTTP(S) origins")
            # Accessing port also rejects malformed or out-of-range values.
            _ = url.port
        return origins

    @classmethod
    def from_environment(cls) -> Self:
        return cls()

    def database_url(self) -> URL:
        return URL.create(
            "postgresql+asyncpg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )
