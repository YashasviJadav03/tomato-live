from math import asin, ceil, cos, radians, sin, sqrt

from app.core.config import Settings
from app.core.geography import Coordinates
from app.orders.policy import OrderStatus


def distance_meters(start: Coordinates, end: Coordinates) -> float:
    latitude = radians(end.lat - start.lat)
    longitude = radians(end.lng - start.lng)
    haversine = sin(latitude / 2) ** 2 + (
        cos(radians(start.lat)) * cos(radians(end.lat)) * sin(longitude / 2) ** 2
    )
    return 2 * 6_371_008.8 * asin(sqrt(min(1.0, haversine)))


def estimate_eta(
    settings: Settings,
    status: OrderStatus,
    rider: Coordinates | None,
    pickup: Coordinates,
    destination: Coordinates,
) -> int | None:
    if status is OrderStatus.DELIVERED:
        return 0
    if rider is None or status not in {OrderStatus.READY, OrderStatus.PICKED_UP}:
        return None
    if status is OrderStatus.READY:
        distance = distance_meters(rider, pickup) + distance_meters(pickup, destination)
        handling = settings.tracking_pickup_seconds
    else:
        distance = distance_meters(rider, destination)
        handling = 0
    return ceil(
        distance * settings.tracking_road_multiplier * 3.6 / settings.tracking_speed_kmh + handling
    )
