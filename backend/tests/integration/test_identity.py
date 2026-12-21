import asyncio
import json
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from secrets import token_urlsafe
from typing import Annotated, cast
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from fastapi import Depends
from geoalchemy2 import WKTElement
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import delete, func, select

from app.actors.models import Actor, ActorRole, RestaurantProfile, RiderProfile
from app.auth.dependencies import (
    CurrentActor,
    require_owner,
    require_resource_access,
    require_roles,
)
from app.auth.passwords import hash_password
from app.auth.security import TokenSigner
from app.cli import demo_accounts
from app.core.config import Settings
from app.core.logging import application_logger
from app.core.resources import Resources
from app.evaluation import service
from app.evaluation.schemas import EvaluationResponse
from app.main import create_app

pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio,
    pytest.mark.skipif(
        os.environ.get("TOMATO_RUN_INTEGRATION") != "1",
        reason="requires migrated PostgreSQL/PostGIS and Redis",
    ),
]

BATCH = {
    "riders": 3,
    "restaurants": 2,
    "customers": 4,
    "near": {"lat": 23.0225, "lng": 72.5714},
    "rider_capacity": 2,
}


@dataclass
class IdentityAPI:
    client: AsyncClient
    resources: Resources
    signer: TokenSigner
    log_stream: StringIO
    created_ids: set[UUID]

    async def account(self, role: ActorRole, *, active: bool = True) -> tuple[Actor, str]:
        actor_id, password = uuid4(), token_urlsafe(24)
        self.created_ids.add(actor_id)
        actor = Actor(
            id=actor_id,
            role=role,
            email=f"{actor_id.hex}@example.com",
            password_hash=await hash_password(password),
            is_active=active,
        )
        async with self.resources.sessions.begin() as session:
            session.add(actor)
        return actor, password


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest_asyncio.fixture
async def api(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[IdentityAPI]:
    secret = SecretStr(token_urlsafe(48))
    settings = Settings.from_environment().model_copy(
        update={
            "enable_eval_actors": True,
            "jwt_secret": secret,
            "access_token_ttl_minutes": 17,
            "eval_max_riders": 100,
            "eval_max_restaurants": 10,
            "eval_max_customers": 300,
            "eval_max_capacity": 5,
        }
    )
    signer = TokenSigner(secret, settings.jwt_issuer, settings.jwt_audience)
    logs = StringIO()
    app = create_app(settings, logger=application_logger(logs))
    created_ids: set[UUID] = set()
    issue = TokenSigner.issue

    def track_issued(signer: TokenSigner, actor_id: UUID, role: ActorRole, ttl: int) -> str:
        created_ids.add(actor_id)
        return issue(signer, actor_id, role, ttl)

    monkeypatch.setattr(TokenSigner, "issue", track_issued)

    @app.post("/test/riders/{actor_id}")
    async def rider_action(
        actor_id: UUID, actor: Annotated[Actor, Depends(require_roles(ActorRole.RIDER))]
    ) -> None:
        require_owner(actor, actor_id)

    @app.get("/test/restaurants", dependencies=[Depends(require_roles(ActorRole.RESTAURANT))])
    async def restaurant_action() -> None:
        return None

    @app.get("/test/customer-data/{owner_id}")
    async def customer_data(owner_id: UUID, actor: CurrentActor) -> None:
        require_resource_access(actor, owner_id=owner_id, owner_role=ActorRole.CUSTOMER)

    @app.get(
        "/test/operations",
        dependencies=[Depends(require_roles(ActorRole.RESTAURANT, ActorRole.ADMIN))],
    )
    async def operations() -> None:
        return None

    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://tomato.test") as client,
    ):
        resources = cast(Resources, app.state.resources)
        try:
            yield IdentityAPI(client, resources, signer, logs, created_ids)
        finally:
            if created_ids:
                async with resources.sessions.begin() as session:
                    await session.execute(delete(Actor).where(Actor.id.in_(created_ids)))


async def test_login_me_and_no_credential_exposure(api: IdentityAPI) -> None:
    actor, password = await api.account(ActorRole.CUSTOMER)
    assert actor.email is not None
    response = await api.client.post(
        "/api/auth/login", json={"email": actor.email.upper(), "password": password}
    )
    assert response.status_code == 200
    payload = response.json()
    assert set(payload) == {"access_token", "token_type", "expires_in", "actor"}
    identity = {"id": str(actor.id), "role": "customer"}
    assert payload["actor"] == identity
    assert payload["token_type"] == "bearer" and payload["expires_in"] == 17 * 60
    assert response.headers["Cache-Control"] == "no-store"

    token = payload["access_token"]
    claims = api.signer.verify(token)
    assert claims.exp - claims.iat == payload["expires_in"]
    me = await api.client.get("/api/auth/me", headers=bearer(token))
    assert me.status_code == 200 and me.json() == identity
    assert "password" not in me.text and "password_hash" not in response.text

    bad_password = password * 30
    rejection = await api.client.post(
        "/api/auth/login", json={"email": actor.email, "password": bad_password, "role": "admin"}
    )
    assert rejection.status_code == 422
    assert rejection.json()["error"]["code"] == "VALIDATION_ERROR"
    assert bad_password not in rejection.text
    logs = api.log_stream.getvalue()
    assert password not in logs and token not in logs
    assert all(json.loads(line)["event"] == "response_started" for line in logs.splitlines())


async def test_generic_login_failure_for_all_unusable_credentials(api: IdentityAPI) -> None:
    actor, _ = await api.account(ActorRole.CUSTOMER)
    inactive, inactive_password = await api.account(ActorRole.CUSTOMER, active=False)
    generated = await api.client.post("/api/eval/actors", json=BATCH)
    assert generated.status_code == 200
    evaluation_actor_id = generated.json()["customers"][0]["id"]
    async with api.resources.sessions() as session:
        evaluation_actor = await session.get(Actor, UUID(evaluation_actor_id))
    assert evaluation_actor is not None
    assert evaluation_actor.email is None and evaluation_actor.password_hash is None

    attempts = [
        (actor.email, token_urlsafe(24)),
        (inactive.email, inactive_password),
        (f"{uuid4().hex}@example.com", token_urlsafe(24)),
        (f"{evaluation_actor_id}@example.com", generated.json()["customers"][0]["token"][:128]),
    ]
    for email, password in attempts:
        response = await api.client.post(
            "/api/auth/login", json={"email": email, "password": password}
        )
        assert response.status_code == 401 and response.headers["WWW-Authenticate"] == "Bearer"
        error = response.json()["error"]
        assert (error["code"], error["message"]) == ("INVALID_CREDENTIALS", "Invalid credentials")
        assert password not in response.text


async def test_me_rejects_inactive_deleted_nonexistent_and_stale_roles(api: IdentityAPI) -> None:
    inactive, _ = await api.account(ActorRole.CUSTOMER, active=False)
    actor, _ = await api.account(ActorRole.CUSTOMER)
    deleted, _ = await api.account(ActorRole.CUSTOMER)
    async with api.resources.sessions.begin() as session:
        await session.execute(delete(Actor).where(Actor.id == deleted.id))
    cases = [
        (inactive.id, ActorRole.CUSTOMER),
        (uuid4(), ActorRole.CUSTOMER),
        (deleted.id, ActorRole.CUSTOMER),
        (actor.id, ActorRole.ADMIN),
    ]
    for actor_id, role in cases:
        response = await api.client.get(
            "/api/auth/me", headers=bearer(api.signer.issue(actor_id, role, 5))
        )
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "INVALID_TOKEN"
        assert response.headers["WWW-Authenticate"] == "Bearer"


async def test_role_and_ownership_boundaries(api: IdentityAPI) -> None:
    customer, _ = await api.account(ActorRole.CUSTOMER)
    rider, _ = await api.account(ActorRole.RIDER)
    admin, _ = await api.account(ActorRole.ADMIN)
    customer_token = bearer(api.signer.issue(customer.id, customer.role, 5))
    rider_token = bearer(api.signer.issue(rider.id, rider.role, 5))
    admin_token = bearer(api.signer.issue(admin.id, admin.role, 5))

    missing = await api.client.get("/api/auth/me")
    assert (
        missing.status_code == 401 and missing.json()["error"]["code"] == "AUTHENTICATION_REQUIRED"
    )
    assert missing.headers["WWW-Authenticate"] == "Bearer"
    assert (
        await api.client.post(f"/test/riders/{rider.id}", headers=customer_token)
    ).status_code == 403
    assert (await api.client.get("/test/restaurants", headers=rider_token)).status_code == 403
    assert (
        await api.client.post(f"/test/riders/{customer.id}", headers=rider_token)
    ).status_code == 403
    assert (
        await api.client.post(f"/test/riders/{rider.id}", headers=rider_token)
    ).status_code == 200
    assert (
        await api.client.get(f"/test/customer-data/{rider.id}", headers=customer_token)
    ).status_code == 404
    assert (
        await api.client.get(f"/test/customer-data/{customer.id}", headers=customer_token)
    ).status_code == 200
    assert (
        await api.client.get(f"/test/customer-data/{customer.id}", headers=admin_token)
    ).status_code == 404
    assert (await api.client.get("/test/operations", headers=admin_token)).status_code == 200


async def test_evaluation_exact_shape_persistence_geography_and_tokens(api: IdentityAPI) -> None:
    response = await api.client.post("/api/eval/actors", json=BATCH)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert response.headers["Cache-Control"] == "no-store"
    assert set(payload) == {"riders", "restaurants", "customers"}
    for name, role in (
        ("riders", "rider"),
        ("restaurants", "restaurant"),
        ("customers", "customer"),
    ):
        assert len(payload[name]) == BATCH[name]
        keys = {"id", "token", "capacity"} if role == "rider" else {"id", "token"}
        for item in payload[name]:
            assert set(item) == keys
            if role == "rider":
                assert item["capacity"] == 2
            result = await api.client.get("/api/auth/me", headers=bearer(item["token"]))
            assert result.status_code == 200
            assert result.json()["id"] == item["id"] and result.json()["role"] == role

    batch = EvaluationResponse.model_validate(payload)
    ids = {
        actor.id for group in (batch.riders, batch.restaurants, batch.customers) for actor in group
    }
    assert len(ids) == 9
    async with api.resources.sessions() as session:
        actors = list(await session.scalars(select(Actor).where(Actor.id.in_(ids))))
        assert len(actors) == 9
        assert all(actor.is_evaluation and actor.role != ActorRole.ADMIN for actor in actors)
        assert all(actor.email is None and actor.password_hash is None for actor in actors)
        capacities = list(
            await session.scalars(
                select(RiderProfile.capacity).where(RiderProfile.actor_id.in_(ids))
            )
        )
        assert capacities == [2, 2, 2]
        pickup_points = (
            (
                await session.execute(
                    select(func.ST_AsText(RestaurantProfile.pickup_location)).where(
                        RestaurantProfile.actor_id.in_(ids)
                    )
                )
            )
            .scalars()
            .all()
        )
        assert pickup_points == ["POINT(72.5714 23.0225)"] * 2


async def test_evaluation_zero_counts_and_concurrent_batches(api: IdentityAPI) -> None:
    empty = await api.client.post(
        "/api/eval/actors", json={**BATCH, "riders": 0, "restaurants": 0, "customers": 0}
    )
    assert empty.status_code == 200 and empty.json() == {
        "riders": [],
        "restaurants": [],
        "customers": [],
    }
    request = {**BATCH, "riders": 0, "restaurants": 0}
    responses = await asyncio.gather(
        *(api.client.post("/api/eval/actors", json=request) for _ in range(3))
    )
    groups = [response.json() for response in responses]
    assert all(response.status_code == 200 for response in responses)
    assert all(group["riders"] == group["restaurants"] == [] for group in groups)
    assert len({row["id"] for group in groups for row in group["customers"]}) == 12


@pytest.mark.parametrize(
    "changes",
    [
        {"riders": -1},
        {"riders": 1.5},
        {"restaurants": "1"},
        {"customers": True},
        {"rider_capacity": 0},
        {"near": {"lat": 90.1, "lng": 0}},
        {"near": {"lat": 0, "lng": 181}},
        {"near": {"lat": "NaN", "lng": 0}},
        {"riders": 101},
        {"restaurants": 11},
        {"customers": 301},
        {"rider_capacity": 6},
        {"role": "admin"},
    ],
)
async def test_evaluation_validation_and_upper_bounds(
    api: IdentityAPI, changes: dict[str, object]
) -> None:
    response = await api.client.post("/api/eval/actors", json={**BATCH, **changes})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert not api.created_ids


async def test_batch_rolls_back_actors_and_riders_on_postgis_insert_failure(
    api: IdentityAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    def invalid_pickup(*, lat: float, lng: float) -> WKTElement:
        return WKTElement("LINESTRING(0 0,1 1)", srid=4326)

    monkeypatch.setattr(service, "geography_point", invalid_pickup)
    result = await api.client.post("/api/eval/actors", json=BATCH)
    assert result.status_code == 500 and result.json()["error"]["code"] == "INTERNAL_ERROR"
    assert "LINESTRING" not in result.text and "LINESTRING" not in api.log_stream.getvalue()
    assert len(api.created_ids) == 9
    async with api.resources.sessions() as session:
        for id_column in (Actor.id, RiderProfile.actor_id, RestaurantProfile.actor_id):
            assert not await session.scalar(select(id_column).where(id_column.in_(api.created_ids)))


async def test_invalid_bearer_token_is_rejected_and_redacted(api: IdentityAPI) -> None:
    malformed = f"invalid-token-{token_urlsafe(24)}"
    response = await api.client.get("/api/auth/me", headers=bearer(malformed))
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert response.json()["error"]["code"] == "INVALID_TOKEN"
    assert malformed not in response.text
    assert malformed not in api.log_stream.getvalue()


async def test_demo_provisioning_can_repeat_with_the_same_local_credentials(
    api: IdentityAPI, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    namespace = uuid4().hex
    emails = {role: f"{role.value}-{namespace}@example.com" for role in ActorRole}
    monkeypatch.setattr(demo_accounts, "DEMO_EMAILS", emails)
    credential_file = tmp_path / ".env.demo.json"
    settings = Settings.from_environment()
    await demo_accounts.provision_demo(settings, credential_file)
    async with api.resources.sessions() as session:
        actors = list(await session.scalars(select(Actor).where(Actor.email.in_(emails.values()))))
    api.created_ids.update(actor.id for actor in actors)
    assert {actor.role: actor.email for actor in actors} == emails

    original = credential_file.read_bytes()
    await demo_accounts.provision_demo(settings, credential_file)
    assert credential_file.read_bytes() == original
    passwords = demo_accounts.local_passwords(credential_file)
    for role, email in emails.items():
        response = await api.client.post(
            "/api/auth/login",
            json={"email": email, "password": passwords.root[role].get_secret_value()},
        )
        assert response.status_code == 200
        assert response.json()["actor"]["role"] == role
