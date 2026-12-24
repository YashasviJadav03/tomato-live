import asyncio
import logging
from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Request

from app.actors.models import Actor, ActorRole
from app.api.dependencies import AppResources, AppSettings
from app.auth.dependencies import require_roles
from app.support.provider import OpenAICompatible
from app.support.schemas import Answer, Ask, Delay
from app.support.service import answer, clarification, resolve, validate_question
from app.support.tools import load_context

router = APIRouter(tags=["Order support"])


@router.post("/api/support/ask")
async def ask(
    body: Ask,
    request: Request,
    resources: AppResources,
    settings: AppSettings,
    actor: Annotated[Actor, Depends(require_roles(ActorRole.CUSTOMER))],
) -> Answer:
    validate_question(body)
    async with resources.sessions() as session:
        await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        order_id = await resolve(session, actor, body)
        if order_id is None:
            return clarification()
        context = await load_context(session, settings, actor, order_id)
    # Never hold a database transaction or connection across an external network call.
    provider = None
    if (
        settings.support_provider == "openai_compatible"
        and settings.support_api_key
        and getattr(request.state, "support_provider_permitted", False)
    ):
        provider = OpenAICompatible(
            settings, cast(asyncio.Semaphore, request.app.state.support_slots)
        )
    return await answer(
        body.question, context, provider, logger=cast(logging.Logger, request.app.state.logger)
    )


@router.get("/api/admin/orders/{id}/delay")
async def inspect_delay(
    id: UUID,
    resources: AppResources,
    settings: AppSettings,
    actor: Annotated[Actor, Depends(require_roles(ActorRole.ADMIN))],
) -> Delay:
    async with resources.sessions() as session:
        await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        context = await load_context(session, settings, actor, id)
        context.invoke("get_delay_reason")
        return context.delay
