import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.middleware.cors import CORSMiddleware

from app.api.health import router
from app.core.config import Settings
from app.core.errors import http_error, validation_error
from app.core.logging import application_logger
from app.core.middleware import REQUEST_ID_HEADER, RequestContextMiddleware
from app.core.resources import open_resources


def create_app(
    settings: Settings | None = None, *, logger: logging.Logger | None = None
) -> FastAPI:
    config = settings if settings is not None else Settings.from_environment()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with open_resources(config) as resources:
            app.state.resources = resources
            try:
                yield
            finally:
                del app.state.resources

    app = FastAPI(
        title="Tomato Live",
        description="Delivery dispatch and live tracking API. Phase 0 exposes service health.",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.settings = config
    app.add_exception_handler(RequestValidationError, validation_error)
    app.add_exception_handler(HTTPException, http_error)
    app.include_router(router)
    app.add_middleware(
        RequestContextMiddleware, logger=logger if logger is not None else application_logger()
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=config.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key", REQUEST_ID_HEADER],
        expose_headers=[REQUEST_ID_HEADER],
    )
    return app
