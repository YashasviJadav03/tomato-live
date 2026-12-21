from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.actors.models import Actor, ActorRole, RestaurantProfile, RiderProfile
from app.auth.passwords import PasswordVerifier
from app.auth.schemas import ActorDetails, LoginRequest


async def authenticate_password(
    sessions: async_sessionmaker[AsyncSession],
    passwords: PasswordVerifier,
    credentials: LoginRequest,
) -> Actor | None:
    async with sessions() as session:
        actor = await session.scalar(select(Actor).where(Actor.email == credentials.email.lower()))
    encoded = actor.password_hash if actor is not None else None
    verified = await passwords.verify(encoded, credentials.password.get_secret_value())
    if actor is None or not verified or not actor.is_active or actor.is_evaluation:
        return None
    return actor


async def public_actor(sessions: async_sessionmaker[AsyncSession], actor: Actor) -> ActorDetails:
    details = ActorDetails(id=actor.id, role=actor.role)
    async with sessions() as session:
        if actor.role == ActorRole.RIDER:
            rider = await session.get(RiderProfile, actor.id)
            if rider is not None:
                details.rider_capacity = rider.capacity
        elif actor.role == ActorRole.RESTAURANT:
            restaurant = await session.get(RestaurantProfile, actor.id)
            if restaurant is not None:
                details.restaurant_name = restaurant.name
    return details
