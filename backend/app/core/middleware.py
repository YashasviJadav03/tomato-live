import logging
import re
from time import perf_counter
from uuid import uuid4

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.types import ASGIApp

from app.core.errors import error_response
from app.core.logging import log_event

REQUEST_ID_HEADER = "X-Request-ID"
REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


class RequestContextMiddleware(BaseHTTPMiddleware):
    def __init__(self, app: ASGIApp, *, logger: logging.Logger) -> None:
        super().__init__(app)
        self.logger = logger

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        start = perf_counter()
        supplied_id = request.headers.get(REQUEST_ID_HEADER, "")
        request_id = supplied_id if REQUEST_ID_PATTERN.fullmatch(supplied_id) else uuid4().hex
        request.state.request_id = request_id

        failure_type = None
        try:
            response = await call_next(request)
        except Exception as exc:
            # Driver exception messages, tracebacks and request data may contain secrets.
            failure_type = type(exc).__name__
            response = error_response(request, 500, "INTERNAL_ERROR", "Internal server error")

        if failure_type is not None:
            log_event(
                self.logger,
                logging.ERROR,
                "request_failed",
                request_id=request_id,
                exception_type=failure_type,
            )

        response.headers[REQUEST_ID_HEADER] = request_id
        log_event(
            self.logger,
            logging.INFO,
            "response_started",
            request_id=request_id,
            status_code=response.status_code,
            duration_ms=round((perf_counter() - start) * 1000, 2),
        )
        return response
