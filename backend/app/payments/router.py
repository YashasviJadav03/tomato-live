from hashlib import sha256
from time import time
from typing import Annotated

from fastapi import APIRouter, Header, Request
from pydantic import ValidationError

from app.api.dependencies import AppResources, AppSettings
from app.core.errors import PublicError
from app.core.rate_limit import enforce
from app.payments.service import PaymentResult, PaymentWebhook, apply_payment
from app.payments.signature import verify_signature

router = APIRouter(prefix="/api/payments", tags=["Payments"])
MAX_WEBHOOK_BODY = 16 * 1024


@router.post(
    "/webhook",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {"type": "object"},
                    "example": {
                        "id": "evt_example_001",
                        "type": "payment.succeeded",
                        "data": {
                            "order_id": "13255e48-1565-4e9a-bc25-416711651375",
                            "amount": 30000,
                        },
                    },
                }
            },
        }
    },
)
async def webhook(
    request: Request,
    resources: AppResources,
    settings: AppSettings,
    signatures: Annotated[
        list[str] | None,
        Header(
            alias="X-Signature",
            description="Required provider signature in t=<seconds>,v1=<hex> format",
        ),
    ] = None,
) -> PaymentResult:
    """Apply a signed mock-provider payment without moving the fulfillment state."""
    await enforce(request, "payment")
    secret = settings.payment_webhook_secret
    if secret is None or not secret.get_secret_value():
        raise PublicError(503, "WEBHOOK_UNAVAILABLE", "Webhook signing is not configured")
    if signatures is None or len(signatures) != 1:
        raise PublicError(401, "INVALID_PAYMENT_SIGNATURE", "Invalid payment signature")

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_WEBHOOK_BODY:
            raise PublicError(413, "PAYMENT_BODY_TOO_LARGE", "Payment body exceeds 16 KiB")
        body.extend(chunk)
    raw = bytes(body)
    verify_signature(
        signatures[0],
        raw,
        secret.get_secret_value().encode(),
        now=int(time()),
        tolerance=settings.payment_webhook_tolerance_seconds,
    )
    try:
        event = PaymentWebhook.model_validate_json(raw)
    except ValidationError:
        raise PublicError(422, "VALIDATION_ERROR", "Invalid payment event") from None
    return await apply_payment(resources.sessions, event, sha256(raw).hexdigest())
