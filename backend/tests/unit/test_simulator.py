from collections import Counter

import pytest

from app.cli.fulfillment_exercise import percentiles
from app.cli.simulator import Config, Movement, failure_types, offsets, passed


def test_evaluator_arrivals_end_inside_window() -> None:
    times = offsets(300, 120)
    assert len(times) == 300
    assert times[0] == 0
    assert times[1] == pytest.approx(0.4)
    assert times[-1] == pytest.approx(119.6)


def test_movement_interpolates_and_clamps() -> None:
    movement = Movement({"lat": 23.0, "lng": 72.0}, {"lat": 23.2, "lng": 72.4}, 10, 6)
    assert movement.at(0) == movement.origin
    assert movement.at(13) == pytest.approx({"lat": 23.1, "lng": 72.2})
    assert movement.at(17) == movement.target


def test_report_rejects_missing_deliveries_and_invariant_violations() -> None:
    counts = Counter(delivered=2, terminal=1)
    assert passed(counts, 2, 1, [0, 0, 0])
    assert not passed(counts, 3, 1, [0, 0, 0])
    assert not passed(counts, 2, 2, [0, 0, 0])
    assert not passed(counts, 2, 1, [0, 1, 0])
    counts["unexpected_429"] = 1
    assert not passed(counts, 2, 1, [0, 0, 0])


def test_tail_metrics_handle_empty_and_small_samples() -> None:
    assert percentiles([]) == {}
    assert percentiles([100, 1, 20, 2, 3]) == {"p50": 3, "p95": 100, "p99": 100}


@pytest.mark.parametrize(
    "url", ["https://example.com", "http://example.com", "http://u:p@localhost"]
)
def test_target_rejects_unauthorized_remote_or_credentials(url: str) -> None:
    with pytest.raises(ValueError, match="Remote runs|without credentials"):
        Config(url=url).check_target()


def test_remote_explicit_https_cannot_use_local_audit() -> None:
    Config(url="https://example.com", allow_remote=True).check_target()
    with pytest.raises(ValueError, match="without database access"):
        Config(url="https://example.com", allow_remote=True, local_db=True).check_target()


def test_failure_summary_excludes_exception_messages() -> None:
    exc = ExceptionGroup(
        "workers failed",
        [ValueError("private input"), ExceptionGroup("nested", [TimeoutError(), ValueError()])],
    )
    assert failure_types(exc) == {"ValueError", "TimeoutError"}
