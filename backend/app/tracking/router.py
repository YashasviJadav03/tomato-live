import asyncio
import logging
import re
from collections.abc import AsyncGenerator, Iterator
from contextlib import suppress
from random import uniform
from time import time
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError
from starlette.responses import StreamingResponse
from starlette.types import Message, Receive, Scope, Send

from app.actors.models import Actor, ActorRole
from app.api.dependencies import AppResources, AppSettings
from app.auth.dependencies import VerifiedClaims, authentication_error, require_roles
from app.core.config import Settings
from app.core.errors import ErrorEnvelope, PublicError
from app.core.logging import log_event
from app.core.resources import Resources
from app.realtime.http import AppHub
from app.realtime.hub import Hub, Subscription
from app.tracking.service import TERMINAL, TrackingUpdate, read_update

router = APIRouter(prefix="/api/orders", tags=["Tracking"])


def frame(event: str, data: BaseModel, version: int | None = None) -> bytes:
    cursor = f"id: {version}\n" if version is not None else ""
    return f"event: {event}\n{cursor}data: {data.model_dump_json()}\n\n".encode()


def cursor_value(header: str | None) -> int | None:
    if header is None:
        return None
    if not re.fullmatch(r"[0-9]{1,10}", header):
        raise PublicError(422, "INVALID_EVENT_CURSOR", "Last-Event-ID must be a decimal version")
    return int(header)


class TrackingResponse(StreamingResponse):
    def __init__(
        self,
        body: AsyncGenerator[bytes, None],
        hub: Hub,
        stream: Subscription,
        send_timeout: float,
        expires: int,
    ) -> None:
        super().__init__(
            body,
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-store, no-cache, no-transform",
                "X-Accel-Buffering": "no",
            },
        )
        self.generator = body
        self.hub = hub
        self.stream = stream
        self.send_timeout = send_timeout
        self.expires = expires

    async def stream_response(self, send: Send) -> None:
        async def bounded_send(message: Message) -> None:
            wait = self.send_timeout
            if message["type"] == "http.response.body" and message.get("body"):
                wait = min(wait, self.expires - time())
            async with asyncio.timeout(wait):
                await send(message)

        try:
            await super().stream_response(bounded_send)
        except TimeoutError:
            # A blocked socket has no unbounded server-side queue. Let a reconnect recover state.
            with suppress(TimeoutError):
                async with asyncio.timeout(self.send_timeout):
                    await send({"type": "http.response.body", "body": b"", "more_body": False})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.hub.unregister(self.stream)
            await self.generator.aclose()


def changes(update: TrackingUpdate) -> Iterator[bytes]:
    for kind, change in update.changes:
        yield frame(kind, change, change.order_version)


def snapshot_frame(update: TrackingUpdate) -> bytes:
    snapshot = update.snapshot
    version = snapshot.order_version
    if update.changes and update.changes[-1][1].order_version == version:
        return frame("snapshot", snapshot)
    return frame("reset" if update.reset else "snapshot", snapshot, version)


async def stream_updates(
    resources: Resources,
    settings: Settings,
    hub: Hub,
    stream: Subscription,
    customer_id: UUID,
    expires: int,
    initial: TrackingUpdate,
) -> AsyncGenerator[bytes, None]:
    loop = asyncio.get_running_loop()
    current = initial.snapshot
    for event in changes(initial):
        yield event
    yield snapshot_frame(initial)
    if current.status in TERMINAL:
        return

    next_poll = loop.time()
    next_heartbeat = loop.time() + settings.tracking_heartbeat_seconds
    while time() < expires:
        wait = max(0, min(next_poll - loop.time(), next_heartbeat - loop.time(), expires - time()))
        if wait > 0:
            with suppress(TimeoutError):
                await asyncio.wait_for(stream.wake.wait(), wait)
        if time() >= expires:
            return
        if stream.wake.is_set() or loop.time() >= next_poll:
            stream.wake.clear()
            try:
                async with asyncio.timeout(min(10, expires - time())), hub.read_slots:
                    async with asyncio.timeout(5):
                        update = await read_update(
                            resources.sessions,
                            settings,
                            stream.order_id,
                            customer_id,
                            current.order_version,
                        )
            except (SQLAlchemyError, TimeoutError) as exc:
                log_event(
                    hub.logger, logging.WARNING, "tracking_read_failed", failure=type(exc).__name__
                )
                return
            if update is None or time() >= expires:
                return
            latest = update.snapshot
            hub.bind_rider(stream, latest.rider_id)
            if latest.rider_id != current.rider_id and latest.rider_id is not None:
                # Catch a GPS commit between reading the assignment and binding the rider key.
                stream.wake.set()
            for event in changes(update):
                yield event
            if update.reset or update.changes or latest.status in TERMINAL:
                yield snapshot_frame(update)
            elif latest.rider_online != current.rider_online:
                yield frame("availability", latest)
            elif (
                latest.location is not None
                and latest.location_revision != current.location_revision
            ):
                yield frame("location", latest)
            elif latest.eta_seconds != current.eta_seconds:
                # A paired assignment may change the estimate without this order's version.
                yield frame("snapshot", latest)
            if latest.status in TERMINAL:
                return
            current = latest
            # Dephase periodic reads when many customers open streams together.
            next_poll = loop.time() + settings.tracking_reconcile_seconds * uniform(0.95, 1.1)
        if loop.time() >= next_heartbeat:
            yield b": heartbeat\n\n"
            next_heartbeat = loop.time() + settings.tracking_heartbeat_seconds


@router.get(
    "/{id}/track",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "Customer-only SSE. Snapshot and reset carry current state. "
            "Status and assignment carry historical transitions with durable version IDs. "
            "Location and availability carry current state without changing the durable cursor.",
            "content": {
                "text/event-stream": {
                    "schema": {"type": "string"},
                    "example": 'event: status\nid: 4\ndata: {"order_id":"<uuid>",'
                    '"status":"READY","assignment_state":null,"order_version":4,'
                    '"occurred_at":"2026-12-22T12:00:00Z"}\n\n',
                }
            },
        },
        401: {"model": ErrorEnvelope},
        403: {"model": ErrorEnvelope},
        404: {"model": ErrorEnvelope},
        422: {"model": ErrorEnvelope},
        503: {"model": ErrorEnvelope},
    },
)
async def track(
    id: UUID,
    actor: Annotated[Actor, Depends(require_roles(ActorRole.CUSTOMER))],
    claims: VerifiedClaims,
    resources: AppResources,
    settings: AppSettings,
    hub: AppHub,
    last_event_id: Annotated[str | None, Header()] = None,
) -> StreamingResponse:
    """Stream an owned order. Admin and other non-customer roles receive HTTP 403.

    Snapshot/reset/location/availability fields are order_id, status, assignment_state,
    rider_id, location, location_timestamp, location_revision, rider_online, eta_seconds,
    eta_quality, order_version, observed_at. Status/assignment fields are order_id, status,
    assignment_state, order_version, occurred_at. Comments are idle heartbeats.
    """
    cursor = cursor_value(last_event_id)
    # Register before reading to catch durable notifications during initialization.
    stream = hub.register(id) if hub.active_count < hub.capacity else None
    responding = False
    try:
        async with asyncio.timeout(5):
            initial = await read_update(resources.sessions, settings, id, actor.id, cursor)
        if initial is None:
            raise PublicError(404, "NOT_FOUND", "Order not found")
        if time() >= claims.exp:
            raise authentication_error("INVALID_TOKEN", "Invalid access token")
        if stream is None:
            # An overloaded gateway still conceals orders outside the customer's ownership.
            stream = hub.register(id)
        hub.bind_rider(stream, initial.snapshot.rider_id)
        body = stream_updates(resources, settings, hub, stream, actor.id, claims.exp, initial)
        response = TrackingResponse(
            body, hub, stream, settings.tracking_send_timeout_seconds, claims.exp
        )
        responding = True
    except (TimeoutError, SQLAlchemyError):
        raise PublicError(
            503, "TRACKING_UNAVAILABLE", "Tracking is temporarily unavailable"
        ) from None
    finally:
        if stream is not None and not responding:
            hub.unregister(stream)
    return response
