import asyncio
import json
import os
from pathlib import Path
from secrets import token_urlsafe
from uuid import uuid4

from pydantic import Field, RootModel, SecretStr
from sqlalchemy import select

from app.actors.models import Actor, ActorRole, RestaurantProfile, RiderProfile
from app.auth.passwords import hash_password, password_matches
from app.core.config import Settings
from app.core.geography import geography_point
from app.core.resources import open_resources

DEMO_EMAILS = {role: f"{role.value}@example.com" for role in ActorRole}


class DemoSetupError(Exception):
    pass


class DemoPasswords(RootModel[dict[ActorRole, SecretStr]]):
    root: dict[ActorRole, SecretStr] = Field(min_length=len(ActorRole), max_length=len(ActorRole))


def local_passwords(path: Path) -> DemoPasswords:
    try:
        file_descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        try:
            return DemoPasswords.model_validate_json(path.read_bytes())
        except ValueError:
            raise DemoSetupError("Demo credential file is invalid.") from None

    with os.fdopen(file_descriptor, "w", encoding="utf-8") as file:
        values = {role: token_urlsafe(24) for role in ActorRole}
        json.dump(values, file, indent=2)
        file.write("\n")
    return DemoPasswords.model_validate(values)


async def provision_demo(settings: Settings, credential_file: Path) -> None:
    if settings.postgres_host not in {"127.0.0.1", "localhost", "::1"}:
        raise DemoSetupError("Demo provisioning requires a loopback PostgreSQL host.")

    passwords = local_passwords(credential_file)
    async with open_resources(settings) as resources, resources.sessions.begin() as session:
        existing = {
            actor.email: actor
            for actor in await session.scalars(
                select(Actor).where(Actor.email.in_(DEMO_EMAILS.values()))
            )
        }
        profiles: list[RiderProfile | RestaurantProfile] = []
        for role, email in DEMO_EMAILS.items():
            password = passwords.root[role].get_secret_value()
            actor = existing.get(email)
            if actor is not None:
                if (
                    actor.role != role
                    or not actor.is_active
                    or actor.is_evaluation
                    or not actor.password_hash
                    or not await password_matches(actor.password_hash, password)
                ):
                    raise DemoSetupError("A demo email conflicts with an existing account.")
                continue

            actor_id = uuid4()
            session.add(
                Actor(
                    id=actor_id, role=role, email=email, password_hash=await hash_password(password)
                )
            )
            if role == ActorRole.RIDER:
                profiles.append(RiderProfile(actor_id=actor_id, capacity=2))
            elif role == ActorRole.RESTAURANT:
                profiles.append(
                    RestaurantProfile(
                        actor_id=actor_id,
                        name="Tomato Live demo restaurant",
                        pickup_location=geography_point(lat=23.0225, lng=72.5714),
                    )
                )
        await session.flush()
        session.add_all(profiles)


if __name__ == "__main__":
    path = Path("../.env.demo.json")
    try:
        asyncio.run(provision_demo(Settings.from_environment(), path))
    except DemoSetupError as exc:
        raise SystemExit(str(exc)) from None
    print("Local demo accounts are ready. Credentials are in ../.env.demo.json.")
