from fastapi import APIRouter, Request, Response

from app.api.dependencies import AppResources, AppSettings
from app.auth.dependencies import AppPasswords, AppTokens, CurrentActor, authentication_error
from app.auth.schemas import ActorDetails, ActorIdentity, LoginRequest, LoginResponse
from app.auth.service import authenticate_password, public_actor
from app.core.errors import ErrorEnvelope
from app.core.rate_limit import enforce

router = APIRouter(prefix="/api/auth", tags=["Authentication"])


@router.post(
    "/login",
    responses={401: {"model": ErrorEnvelope}, 422: {"model": ErrorEnvelope}},
)
async def login(
    credentials: LoginRequest,
    request: Request,
    response: Response,
    resources: AppResources,
    passwords: AppPasswords,
    tokens: AppTokens,
    settings: AppSettings,
) -> LoginResponse:
    """Exchange an active password account for a time-limited bearer token."""
    await enforce(request, "login")
    actor = await authenticate_password(resources.sessions, passwords, credentials)
    if actor is None:
        raise authentication_error("INVALID_CREDENTIALS", "Invalid credentials")
    ttl = settings.access_token_ttl_minutes
    response.headers["Cache-Control"] = "no-store"
    return LoginResponse(
        access_token=tokens.issue(actor.id, actor.role, ttl),
        expires_in=ttl * 60,
        actor=ActorIdentity(id=actor.id, role=actor.role),
    )


@router.get("/me", response_model_exclude_none=True, responses={401: {"model": ErrorEnvelope}})
async def me(actor: CurrentActor, resources: AppResources) -> ActorDetails:
    """Return the current database identity and its role-specific public profile."""
    return await public_actor(resources.sessions, actor)
