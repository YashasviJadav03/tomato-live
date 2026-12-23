from uuid import UUID

from app.core.config import Settings
from app.core.geography import Coordinates
from app.dispatch.routing import Commitment, feasible_sequences, plan_route, sequential_stops


def point(lng: float) -> Coordinates:
    return Coordinates(lat=0, lng=lng)


def pair() -> list[Commitment]:
    return [
        Commitment(UUID(int=1), point(0), point(0.02), False),
        Commitment(UUID(int=2), point(0), point(0.021), False),
    ]


def settings(**overrides: object) -> Settings:
    return Settings.model_validate({"postgres_password": "test", **overrides})


def test_sequences_and_shared_route() -> None:
    orders = pair()
    assert len(feasible_sequences(sequential_stops(orders))) == 6
    plan = plan_route(settings(), point(0), orders)
    assert plan.classification == "BATCHED"
    assert plan.distance_saved_meters is not None and plan.distance_saved_meters > 4000
    assert plan.additional_delay_seconds[orders[0].order_id] == 120
    assert plan.stops[0].kind == "PICKUP"
    assert plan == plan_route(settings(), point(0), orders)


def test_rejects_delay_savings_and_disabled() -> None:
    orders = pair()
    for overrides in (
        {"batch_max_delay_seconds": 0},
        {"batch_max_eta_increase": 0},
        {"batch_min_saving_meters": 10000},
        {"enable_route_batching": False},
    ):
        assert plan_route(settings(**overrides), point(0), orders).classification == "SEQUENTIAL"


def test_already_picked_up_and_stale_location() -> None:
    orders = pair()
    orders[0] = Commitment(orders[0].order_id, point(0), point(0.02), True)
    assert len(feasible_sequences(sequential_stops(orders))) == 3
    assert plan_route(settings(), None, orders).classification == "UNAVAILABLE"
    plan = plan_route(settings(), point(0.01), orders)
    assert all(s.order_id != orders[0].order_id or s.kind == "DROPOFF" for s in plan.stops)


def test_empty_and_zero_distance() -> None:
    assert plan_route(settings(), None, []).classification == "EMPTY"
    order = Commitment(UUID(int=1), point(0), point(0), False)
    plan = plan_route(settings(), point(0), [order])
    assert plan.total_distance_meters == 0
    assert plan.total_duration_seconds == 120


def test_opposite_destinations_and_capacity_above_two() -> None:
    orders = pair()
    orders[1] = Commitment(orders[1].order_id, point(0), point(-0.021), False)
    plan = plan_route(settings(), point(0), orders)
    assert plan.classification == "SEQUENTIAL"
    assert plan.distance_saved_meters == 0
    orders.append(Commitment(UUID(int=3), point(0), point(0.04), False))
    plan = plan_route(settings(), point(0), orders)
    assert plan.active_assignment_count == 3
    assert len(plan.stops) == 6
    assert plan.classification == "SEQUENTIAL"
