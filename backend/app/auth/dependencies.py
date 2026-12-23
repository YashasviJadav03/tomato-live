from collections.abc import Awaitable, Callable
from typing import Annotated, cast
from uuid import UUID

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import InvalidTokenError
from pydantic import ValidationError

from app.actors.models import Actor, ActorRole
from app.api.dependencies import AppResources
from app.auth.passwords import PasswordVerifier
from app.auth.security import TokenClaims, TokenSigner
from app.core.errors import PublicError
from app.core.rate_limit import enforce_actor

_bearer = HTTPBearer(auto_error=False, scheme_name="BearerAuth", bearerFormat="JWT")


async def get_token_signer(request: Request) -> TokenSigner:
    return cast(TokenSigner, request.app.state.token_signer)


async def get_password_verifier(request: Request) -> PasswordVerifier:
    return cast(PasswordVerifier, request.app.state.password_verifier)


AppTokens = Annotated[TokenSigner, Depends(get_token_signer)]
AppPasswords = Annotated[PasswordVerifier, Depends(get_password_verifier)]


def authentication_error(code: str, message: str) -> PublicError:
    return PublicError(401, code, message, headers={"WWW-Authenticate": "Bearer"})


async def get_verified_claims(
    tokens: AppTokens,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> TokenClaims:
    if credentials is None:
        raise authentication_error("AUTHENTICATION_REQUIRED", "Bearer authentication required")
    try:
        return tokens.verify(credentials.credentials)
    except (InvalidTokenError, ValidationError):
        raise authentication_error("INVALID_TOKEN", "Invalid access token") from None


VerifiedClaims = Annotated[TokenClaims, Depends(get_verified_claims)]


async def get_current_actor(
    request: Request, resources: AppResources, claims: VerifiedClaims
) -> Actor:
    async with resources.sessions() as session:
        actor = await session.get(Actor, claims.sub)
    if actor is None or not actor.is_active or actor.role != claims.role:
        raise authentication_error("INVALID_TOKEN", "Invalid access token")
    await enforce_actor(request, actor.id)
    return actor


CurrentActor = Annotated[Actor, Depends(get_current_actor)]


def require_roles(*roles: ActorRole) -> Callable[[Actor], Awaitable[Actor]]:
    async def authorize(actor: CurrentActor) -> Actor:
        if actor.role not in roles:
            raise PublicError(403, "FORBIDDEN", "Access denied")
        return actor

    return authorize


def require_owner(actor: Actor, owner_id: UUID, *, conceal: bool = False) -> None:
    if actor.id != owner_id:
        raise _ownership_error(conceal)


def require_resource_access(
    actor: Actor,
    *,
    owner_id: UUID,
    owner_role: ActorRole,
    additional_roles: tuple[ActorRole, ...] = (),
    conceal: bool = True,
) -> None:
    """Authorize an owner or a role explicitly named by this resource's policy."""
    if actor.role in additional_roles:
        return
    if actor.role != owner_role:
        raise _ownership_error(conceal)
    require_owner(actor, owner_id, conceal=conceal)


def _ownership_error(conceal: bool) -> PublicError:
    if conceal:
        return PublicError(404, "NOT_FOUND", "Resource not found")
    return PublicError(403, "FORBIDDEN", "Access denied")
