"""The forecast check: days until a series reaches a limit, from a fitted line."""

from typing import Any

import pytest
from pydantic import ValidationError

from janus_ops.monitoring.checks import Check, ForecastParams, grade_forecast

DAY = 86400.0


def _check(
    comparison: str | None = "lt", warn: float | None = 14, crit: float | None = 3, **params: Any
) -> Check:
    return Check(
        id="c1", node_id="n1", node_name="node", address="10.0.0.5", kind="forecast",
        params=ForecastParams(metric="fs_used_pct", **params).model_dump(),
        comparison=comparison, warn=warn, crit=crit,
    )  # fmt: skip


def _rows(slope_per_day: float, last: float, n: int = 100) -> list[Any]:
    return [({"mount": "/"}, slope_per_day / DAY, n, last)]


@pytest.mark.parametrize(
    ("per_day", "last", "state", "words"),
    [
        (1.0, 90.0, "warn", "in 10 days"),  # 10 days: warning (< 14)
        (5.0, 90.0, "crit", "in 2 days"),  # 2 days: critical (< 3)
        (0.1, 50.0, "ok", "in 500 days"),
        (-1.0, 50.0, "ok", "not rising"),
        (0.0, 50.0, "ok", "not rising"),
        (1.0, 100.0, "crit", "already at the limit"),
    ],
)
def test_forecast_grades_the_days_left(per_day: float, last: float, state: str, words: str) -> None:
    result = grade_forecast(_check(), _rows(per_day, last))
    assert result.state == state and words in result.output


def test_the_series_that_fills_first_decides() -> None:
    rows = [
        ({"mount": "/"}, 0.1 / DAY, 100, 50.0),
        ({"mount": "/var"}, 5.0 / DAY, 100, 90.0),
    ]
    result = grade_forecast(_check(), rows)
    assert result.state == "crit" and "mount=/var" in result.output


def test_a_custom_limit_and_too_few_points() -> None:
    # a limit of 500 GB: 400 GB now, growing 10 GB a day -> 10 days
    result = grade_forecast(_check(limit=500.0), _rows(10.0, 400.0))
    assert "in 10 days" in result.output
    assert grade_forecast(_check(), _rows(1.0, 90.0, n=3)).state == "unknown"


def test_no_thresholds_is_informative_only() -> None:
    assert grade_forecast(_check(None, None, None), _rows(5.0, 90.0)).state == "ok"


def test_params_are_validated() -> None:
    for bad in ({"window_h": 1}, {"window_h": 5000}, {"limit": 0}, {"labels": {"bad key": "x"}}):
        with pytest.raises(ValidationError):
            ForecastParams(metric="fs_used_pct", **bad)
