"""Bounded authenticated read models for the web console."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from geoalchemy2 import Geometry
from pydantic import BaseModel, ConfigDict
from sqlalchemy import cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.selectable import Subquery

from app.actors.models import Actor, ActorRole, RestaurantProfile, RiderProfile
from app.api.dependencies import AppResources
from app.auth.dependencies import CurrentActor, require_roles
from app.core.errors import PublicError
from app.core.geography import Coordinates
from app.dispatch.eligibility import ACTIVE_ASSIGNMENTS, occupied_slots, valid_pending_offer
from app.dispatch.models import DeliveryAssignment, OfferStatus, RiderOffer
from app.locations.models import RiderLocation
from app.locations.service import FRESH_FOR
from app.orders.models import DispatchJob, Order, OrderEvent
from app.orders.policy import OrderStatus
from app.orders.schemas import AssignmentView, OrderState
from app.orders.service import get_order

router = APIRouter(prefix="/api/console", tags=["Web console"])
Admin = Annotated[Actor, Depends(require_roles(ActorRole.ADMIN))]
Rider = Annotated[Actor, Depends(require_roles(ActorRole.RIDER))]
Customer = Annotated[Actor, Depends(require_roles(ActorRole.CUSTOMER))]
Limit = Annotated[int, Query(ge=1, le=100)]
TERMINAL = (OrderStatus.CANCELLED, OrderStatus.DELIVERED)


class ConsoleOrder(OrderState):
    restaurant_name: str
    rider_id: UUID | None
    pickup_location: Coordinates


class OrderPage(BaseModel):
    items: list[ConsoleOrder]
    more: bool


class ConsoleOffer(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    order_id: UUID
    rider_id: UUID
    status: OfferStatus
    created_at: datetime
    expires_at: datetime
    resolution_reason: str | None


class RiderState(BaseModel):
    id: UUID
    capacity: int
    occupied: int
    online: bool
    seen_at: datetime | None
    location: Coordinates | None


class RiderPanel(BaseModel):
    rider: RiderState
    offers: list[ConsoleOffer]
    observed_at: datetime


class Overview(BaseModel):
    riders: list[RiderState]
    observed_at: datetime
    active_orders: int
    available_riders: int
    offline_riders: int
    occupied_slots: int
    pending_jobs: int
    pending_offers: int


class Decision(BaseModel):
    kind: str
    occurred_at: datetime
    version: int
    reason: str | None = None
    attempt: int | None = None
    rider_id: UUID | None = None
    distance_meters: float | None = None
    replacement: bool = False


class Inspection(BaseModel):
    order: OrderState
    pickup_location: Coordinates
    offers: list[ConsoleOffer]
    events: list[Decision]
    assignment: AssignmentView | None
    attempts: int | None
    job_state: str | None
    observed_at: datetime


@router.get("/orders")
async def orders(
    actor: CurrentActor,
    resources: AppResources,
    limit: Limit = 25,
    offset: Annotated[int, Query(ge=0, le=500)] = 0,
    status: OrderStatus | None = None,
) -> OrderPage:
    pickup = cast(RestaurantProfile.pickup_location, Geometry)
    statement = (
        select(
            Order,
            RestaurantProfile.name,
            DeliveryAssignment.rider_id,
            func.ST_Y(pickup),
            func.ST_X(pickup),
        )
        .join(RestaurantProfile, RestaurantProfile.actor_id == Order.restaurant_id)
        .outerjoin(
            DeliveryAssignment,
            (DeliveryAssignment.order_id == Order.id)
            & DeliveryAssignment.state.in_(ACTIVE_ASSIGNMENTS),
        )
    )
    if actor.role is ActorRole.CUSTOMER:
        statement = statement.where(Order.customer_id == actor.id)
    elif actor.role is ActorRole.RESTAURANT:
        statement = statement.where(Order.restaurant_id == actor.id)
    elif actor.role is ActorRole.RIDER:
        statement = statement.where(DeliveryAssignment.rider_id == actor.id)
    if status is not None:
        statement = statement.where(Order.status == status)
    async with resources.sessions() as session:
        rows = (
            await session.execute(
                statement.order_by(Order.updated_at.desc(), Order.id)
                .offset(offset)
                .limit(limit + 1)
            )
        ).all()
        return OrderPage(
            more=len(rows) > limit and offset + limit <= 500,
            items=[
                ConsoleOrder(
                    **OrderState.model_validate(order).model_dump(),
                    restaurant_name=name,
                    rider_id=rider_id,
                    pickup_location=Coordinates(lat=lat, lng=lng),
                )
                for order, name, rider_id, lat, lng in rows[:limit]
            ],
        )


async def db_time(session: AsyncSession) -> datetime:
    now = (await session.execute(select(func.transaction_timestamp()))).scalar_one()
    if not isinstance(now, datetime):
        raise RuntimeError("PostgreSQL did not return a timestamp")
    return now


async def pickup_point(
    session: AsyncSession, order_id: UUID, customer_id: UUID | None
) -> Coordinates:
    pickup = cast(RestaurantProfile.pickup_location, Geometry)
    query = (
        select(func.ST_Y(pickup), func.ST_X(pickup))
        .select_from(Order)
        .join(RestaurantProfile, RestaurantProfile.actor_id == Order.restaurant_id)
        .where(Order.id == order_id)
    )
    if customer_id is not None:
        query = query.where(Order.customer_id == customer_id)
    row = (await session.execute(query)).one_or_none()
    if row is None:
        raise PublicError(404, "NOT_FOUND", "Order not found")
    return Coordinates(lat=row[0], lng=row[1])


@router.get("/orders/{id}/pickup")
async def customer_pickup(id: UUID, actor: Customer, resources: AppResources) -> Coordinates:
    async with resources.sessions() as session:
        return await pickup_point(session, id, actor.id)


def active_riders() -> Subquery:
    point = cast(RiderLocation.position, Geometry)
    return (
        select(
            RiderProfile.actor_id.label("id"),
            RiderProfile.capacity,
            RiderLocation.last_seen_at.label("seen_at"),
            func.ST_Y(point).label("lat"),
            func.ST_X(point).label("lng"),
            occupied_slots(RiderProfile.actor_id.expression, func.transaction_timestamp()).label(
                "occupied"
            ),
        )
        .join(Actor, Actor.id == RiderProfile.actor_id)
        .outerjoin(RiderLocation, RiderLocation.rider_id == RiderProfile.actor_id)
        .where(Actor.is_active)
        .subquery()
    )


def rider_state(
    id: UUID,
    capacity: int,
    occupied: int,
    seen_at: datetime | None,
    lat: float | None,
    lng: float | None,
    now: datetime,
) -> RiderState:
    online = seen_at is not None and seen_at > now - FRESH_FOR
    return RiderState(
        id=id,
        capacity=capacity,
        occupied=occupied,
        online=online,
        seen_at=seen_at,
        location=Coordinates(lat=lat, lng=lng)
        if online and lat is not None and lng is not None
        else None,
    )


@router.get("/overview")
async def overview(
    actor: Admin, resources: AppResources, limit: Limit = 80, online: bool | None = None
) -> Overview:
    async with resources.sessions() as session:
        now = await db_time(session)
        source = active_riders()
        is_online = source.c.seen_at > now - FRESH_FOR
        query = select(source)
        if online is not None:
            query = query.where(is_online if online else is_online.is_not(True))
        rows = (
            await session.execute(
                query.order_by(source.c.seen_at.desc().nulls_last(), source.c.id).limit(limit)
            )
        ).all()
        counts = (
            await session.execute(
                select(
                    func.count().filter(is_online & (source.c.occupied < source.c.capacity)),
                    func.count().filter(is_online.is_not(True)),
                    func.coalesce(func.sum(source.c.occupied), 0),
                ).select_from(source)
            )
        ).one()
        orders_count, jobs, offers = (
            await session.execute(
                select(
                    select(func.count())
                    .select_from(Order)
                    .where(Order.status.not_in(TERMINAL))
                    .scalar_subquery(),
                    select(func.count())
                    .select_from(DispatchJob)
                    .where(DispatchJob.state.in_(("PENDING", "LEASED")))
                    .scalar_subquery(),
                    select(func.count())
                    .select_from(RiderOffer)
                    .where(valid_pending_offer(now))
                    .scalar_subquery(),
                )
            )
        ).one()
    return Overview(
        riders=[
            rider_state(r.id, r.capacity, r.occupied, r.seen_at, r.lat, r.lng, now) for r in rows
        ],
        observed_at=now,
        active_orders=orders_count,
        available_riders=counts[0],
        offline_riders=counts[1],
        occupied_slots=counts[2],
        pending_jobs=jobs,
        pending_offers=offers,
    )


@router.get("/rider")
async def rider_panel(actor: Rider, resources: AppResources) -> RiderPanel:
    async with resources.sessions() as session:
        now = await db_time(session)
        source = active_riders()
        row = (await session.execute(select(source).where(source.c.id == actor.id))).one_or_none()
        if row is None:
            raise PublicError(404, "RIDER_NOT_FOUND", "Rider profile not found")
        offers = (
            await session.scalars(
                select(RiderOffer)
                .where(RiderOffer.rider_id == actor.id, valid_pending_offer(now))
                .order_by(RiderOffer.expires_at)
                .limit(20)
            )
        ).all()
        return RiderPanel(
            rider=rider_state(
                row.id, row.capacity, row.occupied, row.seen_at, row.lat, row.lng, now
            ),
            offers=[ConsoleOffer.model_validate(offer) for offer in offers],
            observed_at=now,
        )


@router.get("/dispatch/{id}")
async def inspect(id: UUID, actor: Admin, resources: AppResources) -> Inspection:
    order = await get_order(resources.sessions, actor, id)
    async with resources.sessions() as session:
        now = await db_time(session)
        offers = (
            await session.scalars(
                select(RiderOffer)
                .where(RiderOffer.order_id == id)
                .order_by(RiderOffer.created_at.desc(), RiderOffer.id)
                .limit(50)
            )
        ).all()
        timeline = (
            await session.scalars(
                select(OrderEvent)
                .where(OrderEvent.order_id == id)
                .order_by(OrderEvent.version.desc())
                .limit(60)
            )
        ).all()
        job = await session.scalar(select(DispatchJob).where(DispatchJob.order_id == id))
        return Inspection(
            order=order,
            pickup_location=await pickup_point(session, id, None),
            offers=[ConsoleOffer.model_validate(offer) for offer in offers],
            assignment=order.assignment,
            observed_at=now,
            attempts=job.attempts if job else None,
            job_state=job.state if job else None,
            events=[
                Decision(
                    kind=event.event_type,
                    version=event.version,
                    occurred_at=event.occurred_at,
                    **{
                        key: event.payload[key]
                        for key in (
                            "reason",
                            "attempt",
                            "rider_id",
                            "distance_meters",
                            "replacement",
                        )
                        if key in event.payload
                    },
                )
                for event in reversed(timeline)
            ],
        )
