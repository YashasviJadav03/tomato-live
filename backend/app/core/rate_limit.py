import asyncio
import logging
from collections.abc import Awaitable
from hashlib import sha256
from ipaddress import IPv6Address, ip_address
from typing import cast
from uuid import UUID

from fastapi import Request
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import Settings
from app.core.errors import PublicError
from app.core.logging import log_event
from app.core.resources import Resources

# Redis time, refill, debit and expiry execute in a single atomic operation.
TOKEN_BUCKET = """
local limit = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local now = redis.call('TIME')
local ms = tonumber(now[1]) * 1000 + tonumber(now[2]) / 1000
local state = redis.call('HMGET', KEYS[1], 'tokens', 'updated')
local tokens = tonumber(state[1]) or limit
local previous = tonumber(state[2]) or ms
ms = math.max(previous, ms)
tokens = math.min(limit, tokens + (ms - previous) * limit / window)
local wait = 0
if tokens >= 1 then
    tokens = tokens - 1
else
    wait = math.max(1, math.ceil((1 - tokens) * window / limit / 1000))
end
redis.call('HSET', KEYS[1], 'tokens', tokens, 'updated', ms)
redis.call('PEXPIRE', KEYS[1], window)
return wait
"""

AUTH_CATEGORIES = {
    ("POST", "/api/riders/{id}/location"): "location",
    ("GET", "/api/riders/{id}/offers"): "offers",
    ("POST", "/api/riders/{id}/offers/{offerId}/accept"): "accept",
    ("POST", "/api/orders"): "create",
    ("POST", "/api/orders/{id}/status"): "status",
    ("GET", "/api/orders/{id}"): "read",
    ("GET", "/api/orders/{id}/track"): "track",
    ("GET", "/api/riders/{id}/route"): "read",
    ("GET", "/api/auth/me"): "read",
    ("GET", "/api/admin/dispatch/pressure"): "read",
    ("GET", "/api/admin/orders/{id}/delay"): "read",
    ("GET", "/api/console/orders"): "read",
    ("GET", "/api/console/orders/{id}/pickup"): "read",
    ("GET", "/api/console/overview"): "read",
    ("GET", "/api/console/rider"): "read",
    ("GET", "/api/console/dispatch/{id}"): "read",
    ("POST", "/api/support/ask"): "support",
}


def principal_source(request: Request) -> str:
    # Only ASGI peer metadata, never request-supplied forwarding headers.
    try:
        address = ip_address(request.client.host if request.client else "0.0.0.0")
    except ValueError:
        return "unknown"
    if isinstance(address, IPv6Address) and address.ipv4_mapped:
        return str(address.ipv4_mapped)
    return str(address)


def budget_key(settings: Settings, category: str, principal: str) -> str:
    digest = sha256(principal.encode()).hexdigest()
    return f"{settings.rate_limit_namespace}:{category}:{digest}"


def quota(settings: Settings, category: str) -> int:
    return {
        "location": settings.rate_limit_location,
        "offers": settings.rate_limit_offers,
        "accept": settings.rate_limit_accept,
        "create": settings.rate_limit_create,
        "status": settings.rate_limit_status,
        "read": settings.rate_limit_read,
        "track": settings.rate_limit_track,
        "login": settings.rate_limit_login,
        "eval": settings.rate_limit_eval,
        "payment": settings.rate_limit_payment,
        "support": settings.rate_limit_support,
    }[category]


async def consume(redis: Redis, settings: Settings, category: str, principal: str) -> int:
    async with asyncio.timeout(settings.rate_limit_timeout_seconds):
        # redis-py's shared sync/async command type does not narrow to the async result.
        reply = redis.eval(
            TOKEN_BUCKET,
            1,
            budget_key(settings, category, principal),
            quota(settings, category),
            settings.rate_limit_window_seconds * 1000,
        )
        return await cast(Awaitable[int], reply)


async def enforce(
    request: Request,
    category: str,
    *,
    actor_id: UUID | None = None,
) -> None:
    settings = cast(Settings, request.app.state.settings)
    if not settings.enable_rate_limiting:
        return
    resources = cast(Resources, request.app.state.resources)
    principal = (
        f"actor:{actor_id}" if actor_id is not None else f"source:{principal_source(request)}"
    )
    try:
        wait = await consume(resources.redis, settings, category, principal)
    except (RedisError, TimeoutError) as exc:
        logger = cast(logging.Logger, request.app.state.logger)
        log_event(
            logger,
            logging.WARNING,
            "rate_limit_unavailable",
            category=category,
            failure=type(exc).__name__,
        )
        if category in {"login", "eval"}:
            raise PublicError(
                503,
                "RATE_LIMIT_UNAVAILABLE",
                "Please retry shortly",
                headers={"Retry-After": "1"},
            ) from None
        return
    if category == "support" and not wait:
        request.state.support_provider_permitted = True
    if wait:
        raise PublicError(
            429,
            "RATE_LIMIT_EXCEEDED",
            "Request quota exceeded",
            headers={"Retry-After": str(wait)},
        )


async def enforce_actor(request: Request, actor_id: UUID) -> None:
    route_path = getattr(request.scope.get("route"), "path", None)
    category = (
        AUTH_CATEGORIES.get((request.method, route_path)) if isinstance(route_path, str) else None
    )
    if category:
        await enforce(request, category, actor_id=actor_id)
