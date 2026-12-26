import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.middleware.cors import CORSMiddleware

from app.api.console import router as console_router
from app.api.health import router as health_router
from app.api.web import mount_frontend
from app.auth.passwords import PasswordVerifier
from app.auth.router import router as auth_router
from app.auth.security import TokenSigner
from app.core.config import Settings
from app.core.errors import PublicError, http_error, public_error, validation_error
from app.core.logging import application_logger
from app.core.middleware import REQUEST_ID_HEADER, RequestContextMiddleware
from app.core.resources import open_resources
from app.dispatch.admin import router as dispatch_admin_router
from app.dispatch.router import router as offers_router
from app.evaluation.router import router as evaluation_router
from app.locations.router import router as locations_router
from app.orders.router import router as orders_router
from app.payments.router import router as payments_router
from app.realtime.hub import Hub
from app.support.router import router as support_router
from app.tracking.router import router as tracking_router


def create_app(
    settings: Settings | None = None, *, logger: logging.Logger | None = None
) -> FastAPI:
    config = settings if settings is not None else Settings.from_environment()
    if config.jwt_secret is None:
        raise ValueError("JWT_SECRET must be configured before starting the API")
    app_logger = logger if logger is not None else application_logger()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with open_resources(config) as resources:
            app.state.password_verifier = await PasswordVerifier.create()
            app.state.resources = resources
            app.state.support_slots = asyncio.Semaphore(config.support_concurrency)
            hub = Hub(resources.redis, config, app_logger)
            app.state.tracking_hub = hub
            try:
                async with hub.running():
                    yield
            finally:
                del app.state.tracking_hub
                del app.state.resources
                del app.state.password_verifier

    app = FastAPI(
        title="Tomato Live",
        description="Tomato Live identity, order fulfillment, payments, and realtime tracking.",
        version="0.7.0",
        lifespan=lifespan,
    )
    app.state.settings = config
    app.state.logger = app_logger
    app.state.token_signer = TokenSigner(config.jwt_secret, config.jwt_issuer, config.jwt_audience)
    app.add_exception_handler(RequestValidationError, validation_error)
    app.add_exception_handler(HTTPException, http_error)
    app.add_exception_handler(PublicError, public_error)
    app.include_router(health_router)
    app.include_router(console_router)
    app.include_router(auth_router)
    app.include_router(orders_router)
    app.include_router(tracking_router)
    app.include_router(support_router)
    app.include_router(locations_router)
    app.include_router(offers_router)
    app.include_router(dispatch_admin_router)
    app.include_router(payments_router)
    if config.enable_eval_actors:
        app.include_router(evaluation_router)
    app.add_middleware(RequestContextMiddleware, logger=app_logger)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=config.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "Idempotency-Key",
            "Last-Event-ID",
            REQUEST_ID_HEADER,
        ],
        expose_headers=[REQUEST_ID_HEADER, "Retry-After"],
    )
    mount_frontend(app)
    return app
