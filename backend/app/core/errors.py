from http import HTTPStatus
from typing import Any, cast

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException


class ErrorBody(BaseModel):
    code: str
    message: str
    details: list[dict[str, Any]]
    request_id: str


class ErrorEnvelope(BaseModel):
    error: ErrorBody


class PublicError(Exception):
    """An intentional API error with application-authored client-visible text."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        details: list[dict[str, Any]] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(code)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details
        self.headers = headers


async def public_error(request: Request, exc: Exception) -> JSONResponse:
    failure = cast(PublicError, exc)
    return error_response(
        request,
        failure.status_code,
        failure.code,
        failure.message,
        details=failure.details,
        headers=failure.headers,
    )


def error_response(
    request: Request,
    status_code: int,
    code: str,
    message: str,
    *,
    details: list[dict[str, Any]] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        headers=headers,
        content=ErrorEnvelope(
            error=ErrorBody(
                code=code,
                message=message,
                details=details or [],
                request_id=request.state.request_id,
            )
        ).model_dump(mode="json"),
    )


async def validation_error(request: Request, exc: Exception) -> JSONResponse:
    # Pydantic's input, context, messages and nested keys can contain submitted data.
    details = [
        {
            "source": error["loc"][0] if error["loc"] else "request",
            "type": error["type"],
        }
        for error in cast(RequestValidationError, exc).errors()
    ]
    return error_response(
        request, 422, "VALIDATION_ERROR", "Request validation failed", details=details
    )


async def http_error(request: Request, exc: Exception) -> JSONResponse:
    failure = cast(HTTPException, exc)
    if failure.status_code >= 500:
        return error_response(
            request, failure.status_code, "INTERNAL_ERROR", "Internal server error"
        )
    try:
        status = HTTPStatus(failure.status_code)
        code, message = status.name, status.phrase
    except ValueError:
        code, message = "HTTP_ERROR", "Request failed"
    allowed_headers = {"allow", "www-authenticate", "retry-after"}
    headers = {
        key: value
        for key, value in (failure.headers or {}).items()
        if key.lower() in allowed_headers
    }
    return error_response(request, failure.status_code, code, message, headers=headers)
