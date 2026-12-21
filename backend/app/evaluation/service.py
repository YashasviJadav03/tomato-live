from uuid import uuid4

from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.actors.models import Actor, ActorRole, RestaurantProfile, RiderProfile
from app.auth.security import TokenSigner
from app.core.config import Settings
from app.core.errors import PublicError
from app.core.geography import geography_point
from app.evaluation.schemas import EvaluationRequest, EvaluationResponse, IssuedActor, IssuedRider


async def provision_actors(
    sessions: async_sessionmaker[AsyncSession],
    tokens: TokenSigner,
    settings: Settings,
    batch: EvaluationRequest,
) -> EvaluationResponse:
    limits = (
        ("riders", batch.riders, settings.eval_max_riders),
        ("restaurants", batch.restaurants, settings.eval_max_restaurants),
        ("customers", batch.customers, settings.eval_max_customers),
        ("rider_capacity", batch.rider_capacity, settings.eval_max_capacity),
    )
    violations = [
        {"source": "body", "field": field, "type": "less_than_equal", "max": maximum}
        for field, value, maximum in limits
        if value > maximum
    ]
    if violations:
        raise PublicError(422, "VALIDATION_ERROR", "Request validation failed", details=violations)

    def issue(role: ActorRole, count: int) -> list[IssuedActor]:
        return [
            IssuedActor(
                id=actor_id, token=tokens.issue(actor_id, role, settings.eval_token_ttl_minutes)
            )
            for actor_id in (uuid4() for _ in range(count))
        ]

    riders = [
        IssuedRider(id=rider.id, token=rider.token, capacity=batch.rider_capacity)
        for rider in issue(ActorRole.RIDER, batch.riders)
    ]
    restaurants = issue(ActorRole.RESTAURANT, batch.restaurants)
    customers = issue(ActorRole.CUSTOMER, batch.customers)
    actors = [
        {"id": actor.id, "role": role, "is_evaluation": True}
        for role, group in (
            (ActorRole.RIDER, riders),
            (ActorRole.RESTAURANT, restaurants),
            (ActorRole.CUSTOMER, customers),
        )
        for actor in group
    ]

    async with sessions.begin() as session:
        if actors:
            await session.execute(insert(Actor), actors)
        if riders:
            await session.execute(
                insert(RiderProfile),
                [{"actor_id": rider.id, "capacity": rider.capacity} for rider in riders],
            )
        if restaurants:
            point = geography_point(lat=batch.near.lat, lng=batch.near.lng)
            await session.execute(
                insert(RestaurantProfile),
                [
                    {
                        "actor_id": restaurant.id,
                        "name": f"Evaluation restaurant {index}",
                        "pickup_location": point,
                    }
                    for index, restaurant in enumerate(restaurants, start=1)
                ],
            )

    return EvaluationResponse(riders=riders, restaurants=restaurants, customers=customers)
