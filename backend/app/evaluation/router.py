from fastapi import APIRouter, Request, Response

from app.api.dependencies import AppResources, AppSettings
from app.auth.dependencies import AppTokens
from app.core.errors import ErrorEnvelope
from app.core.rate_limit import enforce
from app.evaluation.schemas import EvaluationRequest, EvaluationResponse
from app.evaluation.service import provision_actors

router = APIRouter(prefix="/api/eval", tags=["Evaluation"])


@router.post("/actors", responses={422: {"model": ErrorEnvelope}})
async def create_actors(
    batch: EvaluationRequest,
    request: Request,
    response: Response,
    resources: AppResources,
    tokens: AppTokens,
    settings: AppSettings,
) -> EvaluationResponse:
    """Create an independent batch of token-only actors on evaluation deployments."""
    await enforce(request, "eval")
    response.headers["Cache-Control"] = "no-store"
    return await provision_actors(resources.sessions, tokens, settings, batch)
