import pytest
from pydantic import SecretStr, ValidationError

from app.core.config import Settings


def test_settings_read_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "unit-test-value")
    monkeypatch.setenv("POSTGRES_PORT", "15432")
    monkeypatch.setenv("CORS_ORIGINS", '["http://localhost:5173"]')
    settings = Settings.from_environment()

    assert settings.postgres_port == 15432
    assert settings.cors_origins == ("http://localhost:5173",)
    assert "unit-test-value" not in repr(settings)


def test_password_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    with pytest.raises(ValidationError, match="postgres_password"):
        Settings.from_environment()


def test_database_url_preserves_special_password_characters() -> None:
    settings = Settings(postgres_password=SecretStr("unit:@/%"))
    assert settings.database_url().password == "unit:@/%"
    assert "unit:@/%" not in str(settings.database_url())


@pytest.mark.parametrize("origin", ["*", "https://*.example.test", "https://example.test/path"])
def test_rejects_non_origin_cors_entries(origin: str) -> None:
    with pytest.raises(ValidationError, match="CORS origins"):
        Settings(postgres_password=SecretStr("unit-test-value"), cors_origins=(origin,))


@pytest.mark.parametrize("timeout", [0.0, 10.1, float("nan")])
def test_readiness_timeout_is_bounded(timeout: float) -> None:
    with pytest.raises(ValidationError, match="readiness_timeout_seconds"):
        Settings(postgres_password=SecretStr("unit-test-value"), readiness_timeout_seconds=timeout)


def test_release_revision_is_a_commit_or_development() -> None:
    with pytest.raises(ValidationError, match="release_revision"):
        Settings(postgres_password=SecretStr("unit-test-value"), release_revision="main")


def test_database_connection_pool_is_bounded() -> None:
    with pytest.raises(ValidationError, match="postgres_max_overflow"):
        Settings(postgres_password=SecretStr("unit-test-value"), postgres_max_overflow=-1)
