from dataclasses import dataclass
from itertools import permutations
from math import ceil
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.core.config import Settings
from app.core.geography import Coordinates
from app.tracking.eta import distance_meters

StopType = Literal["PICKUP", "DROPOFF"]


@dataclass(frozen=True, slots=True)
class Commitment:
    order_id: UUID
    pickup: Coordinates
    destination: Coordinates
    picked_up: bool


@dataclass(frozen=True, slots=True)
class Stop:
    order_id: UUID
    kind: StopType
    coordinates: Coordinates


class PlannedStop(BaseModel):
    order_id: UUID
    kind: StopType
    coordinates: Coordinates
    arrival_seconds: int
    leg_distance_meters: float


class RoutePlan(BaseModel):
    classification: Literal["EMPTY", "UNAVAILABLE", "SEQUENTIAL", "BATCHED"]
    reason: str
    active_assignment_count: int
    stops: list[PlannedStop]
    total_distance_meters: float | None = None
    total_duration_seconds: int | None = None
    baseline_distance_meters: float | None = None
    distance_saved_meters: float | None = None
    eta_seconds: dict[UUID, int] = Field(default_factory=dict)
    additional_delay_seconds: dict[UUID, int] = Field(default_factory=dict)


def sequential_stops(commitments: list[Commitment]) -> tuple[Stop, ...]:
    stops = []
    for order in commitments:
        if not order.picked_up:
            stops.append(Stop(order.order_id, "PICKUP", order.pickup))
        stops.append(Stop(order.order_id, "DROPOFF", order.destination))
    return tuple(stops)


def feasible_sequences(stops: tuple[Stop, ...]) -> list[tuple[Stop, ...]]:
    # Only called for two orders (at most 24 permutations).
    return [
        sequence
        for sequence in permutations(stops)
        if all(
            not any(
                prior.order_id == stop.order_id and prior.kind == "DROPOFF"
                for prior in sequence[:index]
            )
            for index, stop in enumerate(sequence)
            if stop.kind == "PICKUP"
        )
    ]


def evaluate(
    settings: Settings, origin: Coordinates, stops: tuple[Stop, ...]
) -> tuple[float, int, list[PlannedStop], dict[UUID, int]]:
    distance = duration = 0.0
    planned = []
    etas = {}
    for stop in stops:
        leg = distance_meters(origin, stop.coordinates) * settings.tracking_road_multiplier
        distance += leg
        duration += leg * 3.6 / settings.tracking_speed_kmh
        planned.append(
            PlannedStop(
                order_id=stop.order_id,
                kind=stop.kind,
                coordinates=stop.coordinates,
                arrival_seconds=ceil(duration),
                leg_distance_meters=leg,
            )
        )
        if stop.kind == "PICKUP":
            duration += settings.tracking_pickup_seconds
        else:
            etas[stop.order_id] = ceil(duration)
        origin = stop.coordinates
    return distance, ceil(duration), planned, etas


def plan_route(
    settings: Settings, location: Coordinates | None, commitments: list[Commitment]
) -> RoutePlan:
    """Commitments are in acceptance order, with provisional offers ordered after accepted ones."""
    count = len(commitments)
    if not count or location is None:
        return RoutePlan(
            classification="EMPTY" if not count else "UNAVAILABLE",
            reason="no_commitments" if not count else "location_unavailable",
            active_assignment_count=count,
            stops=[],
        )
    baseline = sequential_stops(commitments)
    base = evaluate(settings, location, baseline)
    chosen = base
    reason = "batching_disabled" if not settings.enable_route_batching else "not_two_orders"
    if settings.enable_route_batching and count == 2:
        priority = commitments[0].order_id
        baseline_eta = base[3][priority]
        reason = "no_compatible_saving"
        for sequence in feasible_sequences(baseline):
            candidate = evaluate(settings, location, sequence)
            delay = candidate[3][priority] - baseline_eta
            if (
                delay <= settings.batch_max_delay_seconds
                and delay <= baseline_eta * settings.batch_max_eta_increase
                and base[0] - candidate[0] >= settings.batch_min_saving_meters
                and candidate[0] < chosen[0] - 1e-6
            ):
                chosen = candidate
                reason = "compatible_distance_saving"
    return RoutePlan(
        classification="BATCHED" if chosen is not base else "SEQUENTIAL",
        reason=reason,
        active_assignment_count=count,
        stops=chosen[2],
        total_distance_meters=chosen[0],
        total_duration_seconds=chosen[1],
        baseline_distance_meters=base[0],
        distance_saved_meters=max(0, base[0] - chosen[0]),
        eta_seconds=chosen[3],
        additional_delay_seconds={order: eta - base[3][order] for order, eta in chosen[3].items()},
    )
