import asyncio
from collections.abc import Awaitable, Callable
from typing import Annotated, Literal, cast

from asyncpg import PostgresError
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import Settings
from app.core.errors import ErrorEnvelope, error_response
from app.core.resources import Resources

router = APIRouter(prefix="/health", tags=["health"])
DependencyStatus = Literal["up", "down", "timeout"]


class LivenessResponse(BaseModel):
    status: Literal["alive"] = "alive"


class Dependencies(BaseModel):
    postgres: DependencyStatus
    redis: DependencyStatus


class ReadinessResponse(BaseModel):
    status: Literal["ready"] = "ready"
    dependencies: Dependencies


async def get_resources(request: Request) -> Resources:
    return cast(Resources, request.app.state.resources)


async def check_postgres(resources: Resources) -> None:
    async with resources.engine.connect() as connection:
        await connection.execute(text("SELECT 1"))


async def check_redis(resources: Resources) -> None:
    # redis-py shares this method's typing between synchronous and asynchronous clients.
    if not await cast(Awaitable[bool], resources.redis.ping()):
        raise RedisError("Unexpected ping response")


async def probe(
    check: Callable[[Resources], Awaitable[None]], resources: Resources, budget_seconds: float
) -> DependencyStatus:
    try:
        async with asyncio.timeout(budget_seconds):
            await check(resources)
    except TimeoutError:
        return "timeout"
    except (OSError, PostgresError, SQLAlchemyError, RedisError):
        return "down"
    return "up"


@router.get("/live")
async def live() -> LivenessResponse:
    return LivenessResponse()


@router.get("/ready", response_model=ReadinessResponse, responses={503: {"model": ErrorEnvelope}})
async def ready(
    request: Request, resources: Annotated[Resources, Depends(get_resources)]
) -> ReadinessResponse | JSONResponse:
    settings = cast(Settings, request.app.state.settings)
    postgres, redis = await asyncio.gather(
        probe(check_postgres, resources, settings.readiness_timeout_seconds),
        probe(check_redis, resources, settings.readiness_timeout_seconds),
    )
    dependencies = Dependencies(postgres=postgres, redis=redis)
    if postgres == redis == "up":
        return ReadinessResponse(dependencies=dependencies)
    return error_response(
        request,
        503,
        "DEPENDENCIES_UNAVAILABLE",
        "Required dependencies are unavailable",
        details=[dependencies.model_dump()],
    )
