from datetime import UTC, datetime

import pytest

from app.core.config import Settings
from app.dispatch.pressure import classify_pressure


@pytest.mark.parametrize(
    "demand,supply,level,radius,retry",
    [
        (0, 0, "NORMAL", 5000, 2),
        (2, 2, "NORMAL", 5000, 2),
        (3, 2, "ELEVATED", 7500, 1.5),
        (5, 2, "HIGH", 10000, 1),
        (1, 0, "HIGH", 10000, 1),
    ],
)
def test_pressure(demand: int, supply: int, level: str, radius: int, retry: float) -> None:
    config = Settings.model_validate({"postgres_password": "test"})
    result = classify_pressure(config, demand, supply, datetime.now(UTC))
    assert result.surge_level == level
    assert result.effective_radius_meters == radius
    assert result.retry_seconds == retry
    assert result.demand_to_supply_ratio == (demand / supply if supply else None)


def test_pressure_flag_and_radius_cap() -> None:
    config = Settings.model_validate({"postgres_password": "test", "surge_max_radius_meters": 6000})
    result = classify_pressure(config, 10, 1, datetime.now(UTC))
    assert result.effective_radius_meters == 6000
    disabled = config.model_copy(update={"enable_surge_dispatch": False})
    assert classify_pressure(disabled, 10, 1, datetime.now(UTC)).effective_radius_meters == 5000
