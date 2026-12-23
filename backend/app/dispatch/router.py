from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import func, select

from app.actors.models import Actor, ActorRole
from app.api.dependencies import AppResources, AppSettings
from app.auth.dependencies import require_owner, require_roles
from app.dispatch.acceptance import AcceptanceResult, accept_offer
from app.dispatch.eligibility import valid_pending_offer
from app.dispatch.models import RiderOffer
from app.dispatch.routes import read_route
from app.dispatch.routing import RoutePlan

router = APIRouter(prefix="/api/riders", tags=["Rider offers"])


class OfferSummary(BaseModel):
    offer_id: UUID
    order_id: UUID


class OffersResponse(BaseModel):
    offers: list[OfferSummary]


@router.get("/{id}/offers")
async def get_offers(
    id: UUID,
    actor: Annotated[Actor, Depends(require_roles(ActorRole.RIDER))],
    resources: AppResources,
) -> OffersResponse:
    """List the authenticated rider's unexpired pending delivery offers."""
    require_owner(actor, id, conceal=True)
    async with resources.sessions() as session:
        rows = await session.execute(
            select(RiderOffer.id, RiderOffer.order_id)
            .where(
                RiderOffer.rider_id == actor.id,
                valid_pending_offer(func.statement_timestamp()),
            )
            .order_by(RiderOffer.created_at, RiderOffer.id)
        )
        return OffersResponse(
            offers=[
                OfferSummary(offer_id=offer_id, order_id=order_id)
                for offer_id, order_id in rows.tuples()
            ]
        )


@router.post("/{id}/offers/{offerId}/accept")
async def accept(
    id: UUID,
    offerId: UUID,
    actor: Annotated[Actor, Depends(require_roles(ActorRole.RIDER))],
    resources: AppResources,
    settings: AppSettings,
) -> AcceptanceResult:
    """Accept a pending offer or return its already committed assignment. No body is required."""
    require_owner(actor, id, conceal=True)
    return await accept_offer(resources.sessions, actor.id, offerId, settings)


@router.get("/{id}/route")
async def rider_route(
    id: UUID,
    actor: Annotated[Actor, Depends(require_roles(ActorRole.RIDER))],
    resources: AppResources,
    settings: AppSettings,
) -> RoutePlan:
    """Advisory remaining route for accepted assignments only."""
    require_owner(actor, id, conceal=True)
    async with resources.sessions() as session:
        return await read_route(session, settings, actor.id)
