from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Response

from app.actors.models import Actor, ActorRole
from app.api.dependencies import AppResources
from app.auth.dependencies import CurrentActor, require_roles
from app.orders import service
from app.orders.schemas import CreatedOrder, CreateOrder, OrderState, OrderView, StatusChange

router = APIRouter(prefix="/api/orders", tags=["Orders"])


@router.post("", status_code=201)
async def create(
    body: CreateOrder,
    key: Annotated[str, Header(alias="Idempotency-Key", pattern=r"^[!-~]{1,128}$")],
    actor: Annotated[Actor, Depends(require_roles(ActorRole.CUSTOMER))],
    resources: AppResources,
    response: Response,
) -> CreatedOrder:
    """Create an order or return the original response for a matching retry."""
    result, code = await service.create_order(resources.sessions, actor, key, body)
    response.status_code = code
    return result


@router.get("/{id}", response_model_exclude_none=True)
async def get(id: UUID, actor: CurrentActor, resources: AppResources) -> OrderView:
    """Read order data authorized for the current actor."""
    return await service.get_order(resources.sessions, actor, id)


@router.post("/{id}/status")
async def update(
    id: UUID, body: StatusChange, actor: CurrentActor, resources: AppResources
) -> OrderState:
    """Apply a lifecycle transition and enqueue initial dispatch on READY."""
    return await service.change_status(resources.sessions, actor, id, body)
