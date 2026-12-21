from datetime import UTC

import pytest
from pydantic import ValidationError

from app.core.geography import geography_point
from app.locations.candidates import nearby_rider_query
from app.locations.schemas import LocationPing


@pytest.mark.parametrize(("lat", "lng"), [(-90, -180), (90, 180), (0, 0), (-23.1, -72.2)])
def test_geographic_bounds(lat: float, lng: float) -> None:
    ping = LocationPing.model_validate({"lat": lat, "lng": lng})
    assert (ping.lat, ping.lng, ping.recorded_at) == (lat, lng, None)


def test_timestamp_is_normalized_to_utc() -> None:
    ping = LocationPing.model_validate(
        {"lat": 0, "lng": 0, "recorded_at": "2026-12-21T17:00:00+05:30"}
    )
    assert ping.recorded_at is not None and ping.recorded_at.tzinfo == UTC
    assert (ping.recorded_at.hour, ping.recorded_at.minute) == (11, 30)


@pytest.mark.parametrize(
    "changes",
    [
        {"lat": 90.01},
        {"lng": -180.01},
        {"lat": float("inf")},
        {"lng": float("nan")},
        {"lat": True},
        {"lng": False},
        {"lat": "0"},
        {"recorded_at": "2026-12-21T11:30:00"},
        {"recorded_at": "bad"},
        {"recorded_at": 1797840000},
        {"rider_id": "other"},
    ],
)
def test_invalid_location_inputs(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        LocationPing.model_validate({"lat": 0, "lng": 0, **changes})


@pytest.mark.parametrize(
    ("radius", "limit"), [(0, 1), (100001, 1), (float("nan"), 1), (1, 0), (1, 101)]
)
def test_candidate_query_bounds(radius: float, limit: int) -> None:
    with pytest.raises(ValueError):
        nearby_rider_query(geography_point(lat=0, lng=0), radius, limit)
