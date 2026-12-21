from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID, uuid4

import jwt
from pydantic import BaseModel, Field, SecretStr

from app.actors.models import ActorRole

JWT_ALGORITHM = "HS256"
MAX_TOKEN_LENGTH = 4096


class TokenClaims(BaseModel):
    sub: UUID
    role: ActorRole
    iat: Annotated[int, Field(strict=True)]
    exp: Annotated[int, Field(strict=True)]
    iss: str
    aud: str
    jti: UUID


@dataclass(frozen=True)
class TokenSigner:
    secret: SecretStr
    issuer: str
    audience: str

    def issue(self, actor_id: UUID, role: ActorRole, ttl_minutes: int) -> str:
        now = int(datetime.now(UTC).timestamp())
        claims = TokenClaims(
            sub=actor_id,
            role=role,
            iat=now,
            exp=now + ttl_minutes * 60,
            iss=self.issuer,
            aud=self.audience,
            jti=uuid4(),
        )
        return jwt.encode(
            claims.model_dump(mode="json"), self.secret.get_secret_value(), algorithm=JWT_ALGORITHM
        )

    def verify(self, token: str) -> TokenClaims:
        if len(token) > MAX_TOKEN_LENGTH:
            raise jwt.InvalidTokenError("Token exceeds allowed size")
        payload = jwt.decode(
            token,
            self.secret.get_secret_value(),
            algorithms=[JWT_ALGORITHM],
            issuer=self.issuer,
            audience=self.audience,
            options={"require": list(TokenClaims.model_fields), "strict_aud": True},
        )
        claims = TokenClaims.model_validate(payload)
        if claims.exp <= claims.iat:
            raise jwt.InvalidTokenError("Invalid token lifetime")
        return claims
