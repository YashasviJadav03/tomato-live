from itertools import product
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.actors.models import ActorRole
from app.core.errors import PublicError
from app.orders.policy import MAX_AMOUNT, OrderStatus, PaymentStatus, validate_transition
from app.orders.schemas import CreateOrder, fingerprint

PLACED = OrderStatus.PLACED
ACCEPTED = OrderStatus.ACCEPTED
READY = OrderStatus.READY
PICKED_UP = OrderStatus.PICKED_UP
DELIVERED = OrderStatus.DELIVERED
CANCELLED = OrderStatus.CANCELLED
PAID = PaymentStatus.SUCCEEDED

ALLOWED = {
    (PLACED, ACCEPTED),
    (ACCEPTED, READY),
    (READY, PICKED_UP),
    (PICKED_UP, DELIVERED),
    (PLACED, CANCELLED),
    (ACCEPTED, CANCELLED),
}


@pytest.mark.parametrize(("current", "target"), tuple(product(OrderStatus, repeat=2)))
def test_full_transition_matrix(current: OrderStatus, target: OrderStatus) -> None:
    role = ActorRole.RIDER if target in {PICKED_UP, DELIVERED} else ActorRole.RESTAURANT
    if (current, target) in ALLOWED:
        validate_transition(current, target, role, PAID, "Cancelled", assigned_rider=True)
    else:
        with pytest.raises(PublicError, match="INVALID_ORDER_TRANSITION"):
            validate_transition(current, target, role, PAID, "Cancelled", assigned_rider=True)


def test_roles_payment_and_cancellation_requirements() -> None:
    validate_transition(PLACED, CANCELLED, ActorRole.CUSTOMER, PaymentStatus.PENDING)
    with pytest.raises(PublicError, match="FORBIDDEN"):
        validate_transition(ACCEPTED, CANCELLED, ActorRole.CUSTOMER, PAID, "Changed mind")
    with pytest.raises(PublicError, match="VALIDATION_ERROR"):
        validate_transition(ACCEPTED, CANCELLED, ActorRole.RESTAURANT, PAID)
    with pytest.raises(PublicError, match="PAYMENT_REQUIRED"):
        validate_transition(PLACED, ACCEPTED, ActorRole.RESTAURANT, PaymentStatus.PENDING)
    with pytest.raises(PublicError, match="FORBIDDEN"):
        validate_transition(READY, PICKED_UP, ActorRole.RIDER, PAID)
    with pytest.raises(PublicError, match="FORBIDDEN"):
        validate_transition(PLACED, ACCEPTED, ActorRole.ADMIN, PAID)


def test_normalized_fingerprint_and_exact_item_total() -> None:
    restaurant = uuid4()
    first = CreateOrder.model_validate_json(
        f'{{"restaurant_id":"{restaurant}", "items":[{{"name":" Curry ","quantity":2,'
        '"unit_price":15000}], "delivery_location":{"lng":0,"lat":-0.0}}'
    )
    equivalent = CreateOrder.model_validate(
        {
            "delivery_location": {"lat": 0, "lng": 0},
            "total": 30000,
            "currency": "INR",
            "restaurant_id": str(restaurant),
            "items": [{"unit_price": 15000, "quantity": 2, "name": "Curry"}],
        }
    )
    assert first.total == 30000 and fingerprint(first) == fingerprint(equivalent)
    for change in (
        {"restaurant_id": uuid4()},
        {"delivery_location": {"lat": 1, "lng": 0}},
        {"items": [{"name": "Rice", "quantity": 2, "unit_price": 15000}]},
        {"items": None},
    ):
        assert fingerprint(
            CreateOrder.model_validate({**equivalent.model_dump(), **change})
        ) != fingerprint(first)


@pytest.mark.parametrize(
    "override",
    [
        {"total": -1},
        {"total": 0},
        {"total": True},
        {"total": 100.0},
        {"total": MAX_AMOUNT + 1},
        {"total": None},
        {"items": []},
        {"currency": "USD"},
        {"status": "ACCEPTED"},
        {"customer_id": "other"},
        {"assigned_rider_id": "other"},
        {"payment_status": "SUCCEEDED"},
        {"items": [{"name": "Rice", "unit_price": MAX_AMOUNT, "quantity": 1000}]},
        {"items": [{"name": "Rice", "unit_price": 100, "quantity": 1001}]},
        {"items": [{"name": "Rice", "unit_price": 100, "quantity": False}]},
        {"items": [{"name": "Rice", "unit_price": -1, "quantity": 1}]},
        {"items": [{"name": "Rice", "unit_price": 100, "quantity": 1}], "total": 101},
        {"delivery_location": {"lat": float("inf"), "lng": 0}},
        {"delivery_location": {"lat": 10, "lng": 181}},
        {"delivery_location": None},
    ],
)
def test_rejects_invalid_order_inputs(override: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        CreateOrder.model_validate(
            {
                "restaurant_id": uuid4(),
                "total": 100,
                "delivery_location": {"lat": 0, "lng": 0},
                **override,
            }
        )
