import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.core.geography import Coordinates
from app.orders.policy import OrderStatus
from app.tracking.eta import distance_meters, estimate_eta


def test_tracking_eta_estimates_and_phases() -> None:
    config = Settings.model_validate({"postgres_password": "test"})
    origin = Coordinates(lat=0, lng=0)
    near = Coordinates(lat=0, lng=0.01)
    far = Coordinates(lat=0, lng=0.02)
    assert distance_meters(origin, near) == pytest.approx(1111.95, abs=0.01)
    assert estimate_eta(config, OrderStatus.READY, far, origin, near) == 871
    assert estimate_eta(config, OrderStatus.PICKED_UP, far, origin, near) == 251
    assert estimate_eta(config, OrderStatus.READY, origin, origin, origin) == 120
    assert estimate_eta(config, OrderStatus.PICKED_UP, origin, origin, origin) == 0
    assert estimate_eta(config, OrderStatus.DELIVERED, None, origin, near) == 0
    for state in (OrderStatus.PLACED, OrderStatus.ACCEPTED, OrderStatus.CANCELLED):
        assert estimate_eta(config, state, far, origin, near) is None
    assert estimate_eta(config, OrderStatus.READY, None, origin, near) is None
    assert distance_meters(Coordinates(lat=0, lng=-179.99), Coordinates(lat=0, lng=179.99)) < 2300
    assert distance_meters(origin, Coordinates(lat=0, lng=180)) > 20_000_000


@pytest.mark.parametrize(
    "field,value",
    [
        ("tracking_speed_kmh", 0),
        ("tracking_road_multiplier", float("inf")),
        ("tracking_pickup_seconds", -1),
        ("tracking_reconcile_seconds", 0),
        ("tracking_max_streams", 0),
        ("outbox_batch_size", 129),
    ],
)
def test_tracking_configuration_bounds(field: str, value: float) -> None:
    with pytest.raises(ValidationError):
        Settings.model_validate({"postgres_password": "test", field: value})
