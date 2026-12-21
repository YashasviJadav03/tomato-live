from datetime import UTC, datetime
from pathlib import Path
from secrets import token_urlsafe
from uuid import uuid4

import jwt
import pytest
from dotenv import dotenv_values
from pydantic import SecretStr, ValidationError

from app.actors.models import ActorRole
from app.auth.passwords import PasswordVerifier, hash_password, password_matches
from app.auth.security import TokenSigner
from app.cli.local_env import initialize_local_env
from app.core.config import Settings
from app.main import create_app


@pytest.fixture
def signer() -> TokenSigner:
    return TokenSigner(SecretStr(token_urlsafe(48)), "test-issuer", "test-audience")


def test_token_round_trip_and_expiry_interval(signer: TokenSigner) -> None:
    actor_id = uuid4()
    claims = signer.verify(signer.issue(actor_id, ActorRole.RIDER, 17))
    assert (claims.sub, claims.role, claims.exp - claims.iat) == (actor_id, ActorRole.RIDER, 1020)
    assert (claims.iss, claims.aud) == (signer.issuer, signer.audience)
    assert claims.jti != signer.verify(signer.issue(actor_id, ActorRole.RIDER, 17)).jti


@pytest.mark.parametrize(
    "case",
    [
        "expired",
        "wrong-key",
        "algorithm",
        "issuer",
        "audience",
        "subject",
        "role",
        "bad-issued-at",
        "bad-token-id",
        "lifetime",
    ],
)
def test_rejects_invalid_tokens(signer: TokenSigner, case: str) -> None:
    now = int(datetime.now(UTC).timestamp())
    claims: dict[str, object] = {
        "sub": str(uuid4()),
        "role": "rider",
        "iat": now - 5,
        "exp": now + 600,
        "iss": signer.issuer,
        "aud": signer.audience,
        "jti": str(uuid4()),
    }
    key = signer.secret.get_secret_value()
    algorithm = "HS256"
    changes: dict[str, tuple[str, object]] = {
        "expired": ("exp", now - 1),
        "issuer": ("iss", "other"),
        "audience": ("aud", "other"),
        "subject": ("sub", "invalid"),
        "role": ("role", "unknown"),
        "bad-issued-at": ("iat", [now]),
        "bad-token-id": ("jti", "invalid"),
        "lifetime": ("iat", now + 600),
    }
    if case == "wrong-key":
        key = token_urlsafe(48)
    elif case == "algorithm":
        algorithm = "HS384"
    else:
        name, value = changes[case]
        claims[name] = value

    with pytest.raises((jwt.InvalidTokenError, ValidationError)):
        signer.verify(jwt.encode(claims, key, algorithm=algorithm))


@pytest.mark.parametrize("claim", ["sub", "role", "iat", "exp", "iss", "aud", "jti"])
def test_rejects_missing_required_claims(signer: TokenSigner, claim: str) -> None:
    issued = signer.verify(signer.issue(uuid4(), ActorRole.CUSTOMER, 10))
    claims = issued.model_dump(mode="json", exclude={claim})
    with pytest.raises(jwt.MissingRequiredClaimError):
        signer.verify(jwt.encode(claims, signer.secret.get_secret_value(), algorithm="HS256"))


@pytest.mark.asyncio
async def test_argon2id_password_verification() -> None:
    password = token_urlsafe(24)
    password_hash = await hash_password(password)
    assert password_hash.startswith("$argon2id$")
    assert await password_matches(password_hash, password)
    assert not await password_matches(password_hash, token_urlsafe(24))
    verifier = await PasswordVerifier.create()
    assert not await verifier.verify(None, password)


def test_required_signing_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JWT_SECRET", raising=False)
    with pytest.raises(ValueError, match="JWT_SECRET must be configured"):
        create_app(Settings(postgres_password=SecretStr(token_urlsafe(24))))
    with pytest.raises(ValidationError, match="jwt_secret"):
        Settings(postgres_password=SecretStr(token_urlsafe(24)), jwt_secret=SecretStr("short"))


def test_local_env_initialization_preserves_existing_values(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_bytes(
        b"POSTGRES_PASSWORD=preexisting-local-value\r\n# unrelated\r\nAPI_PORT=8080\r\n"
    )
    original = env_file.read_bytes()
    initialize_local_env(env_file)
    updated = env_file.read_bytes()

    assert updated.startswith(original)
    secret = dotenv_values(env_file)["JWT_SECRET"]
    assert secret is not None and len(secret) >= 32
    initialize_local_env(env_file)
    assert env_file.read_bytes() == updated
