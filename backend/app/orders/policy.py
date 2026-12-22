from enum import StrEnum

from app.actors.models import ActorRole
from app.core.errors import PublicError

MAX_AMOUNT = 10**12
MAX_QUANTITY = 1000


class OrderStatus(StrEnum):
    PLACED = "PLACED"
    ACCEPTED = "ACCEPTED"
    READY = "READY"
    PICKED_UP = "PICKED_UP"
    DELIVERED = "DELIVERED"
    CANCELLED = "CANCELLED"


class PaymentStatus(StrEnum):
    PENDING = "PENDING"
    SUCCEEDED = "SUCCEEDED"


TRANSITIONS = {
    OrderStatus.PLACED: frozenset({OrderStatus.ACCEPTED, OrderStatus.CANCELLED}),
    OrderStatus.ACCEPTED: frozenset({OrderStatus.READY, OrderStatus.CANCELLED}),
    OrderStatus.READY: frozenset({OrderStatus.PICKED_UP}),
    OrderStatus.PICKED_UP: frozenset({OrderStatus.DELIVERED}),
    OrderStatus.DELIVERED: frozenset(),
    OrderStatus.CANCELLED: frozenset(),
}


def validate_transition(
    current: OrderStatus,
    target: OrderStatus,
    role: ActorRole,
    payment: PaymentStatus,
    reason: str | None = None,
    *,
    assigned_rider: bool = False,
) -> None:
    """Evaluate the state and role policy after the caller checks ownership and locks the row."""
    if target not in TRANSITIONS[current]:
        raise PublicError(409, "INVALID_ORDER_TRANSITION", "Order cannot enter the requested state")

    if target in {OrderStatus.PICKED_UP, OrderStatus.DELIVERED}:
        permitted = role is ActorRole.RIDER and assigned_rider
    elif target is OrderStatus.CANCELLED and current is OrderStatus.PLACED:
        permitted = role in {ActorRole.CUSTOMER, ActorRole.RESTAURANT}
    else:
        permitted = role is ActorRole.RESTAURANT
    if not permitted:
        raise PublicError(403, "FORBIDDEN", "Access denied")

    if (
        target
        in {OrderStatus.ACCEPTED, OrderStatus.READY, OrderStatus.PICKED_UP, OrderStatus.DELIVERED}
        and payment is not PaymentStatus.SUCCEEDED
    ):
        raise PublicError(409, "PAYMENT_REQUIRED", "Order payment must succeed first")
    if target is OrderStatus.CANCELLED and current is OrderStatus.ACCEPTED and not reason:
        raise PublicError(422, "VALIDATION_ERROR", "A cancellation reason is required")
