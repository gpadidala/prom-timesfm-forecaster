from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from prom_timesfm.api.schemas import (
    BatchForecastItem,
    BatchForecastRequest,
    ForecastRequest,
    ForecastResponse,
    SeriesForecast,
)


class TestForecastRequest:
    def test_minimal(self) -> None:
        r = ForecastRequest(promql="up")
        assert r.context_seconds == 86_400
        assert r.step_seconds == 60
        assert r.horizon_steps == 60
        assert r.quantiles == [0.1, 0.5, 0.9]

    def test_quantiles_sorted_and_validated(self) -> None:
        r = ForecastRequest(promql="up", quantiles=[0.9, 0.5, 0.1])
        assert r.quantiles == [0.1, 0.5, 0.9]
        with pytest.raises(ValidationError):
            ForecastRequest(promql="up", quantiles=[0.0])
        with pytest.raises(ValidationError):
            ForecastRequest(promql="up", quantiles=[1.0])

    def test_extra_fields_forbidden(self) -> None:
        with pytest.raises(ValidationError, match="extra"):
            ForecastRequest(promql="up", typo="foo")  # type: ignore[call-arg]

    def test_horizon_bounds(self) -> None:
        with pytest.raises(ValidationError):
            ForecastRequest(promql="up", horizon_steps=0)
        with pytest.raises(ValidationError):
            ForecastRequest(promql="up", horizon_steps=10_000)

    def test_context_bounds(self) -> None:
        with pytest.raises(ValidationError):
            ForecastRequest(promql="up", context_seconds=10)


class TestBatchForecastRequest:
    def test_round_trip(self) -> None:
        b = BatchForecastRequest(
            items=[
                BatchForecastItem(name="qps", promql="rate(http_requests_total[5m])"),
                BatchForecastItem(name="cpu", promql="rate(node_cpu_seconds_total[5m])"),
            ]
        )
        assert len(b.items) == 2

    def test_empty_items_rejected(self) -> None:
        with pytest.raises(ValidationError):
            BatchForecastRequest(items=[])


class TestSeriesForecast:
    def test_construction(self) -> None:
        s = SeriesForecast(
            labels={"service": "api"},
            point=[1.0, 2.0, 3.0],
            p10=[0.9, 1.9, 2.9],
            p50=[1.0, 2.0, 3.0],
            p90=[1.1, 2.1, 3.1],
        )
        assert s.point == [1.0, 2.0, 3.0]


class TestForecastResponse:
    def test_serialises(self) -> None:
        r = ForecastResponse(
            generated_at=datetime(2026, 5, 6, 10, 0, 0, tzinfo=UTC),
            horizon_steps=2,
            step_seconds=60,
            series=[
                SeriesForecast(
                    labels={"a": "b"},
                    point=[1.0, 2.0],
                    p10=[0.9, 1.9],
                    p50=[1.0, 2.0],
                    p90=[1.1, 2.1],
                )
            ],
        )
        d = r.model_dump(mode="json")
        assert d["horizon_steps"] == 2
        assert d["series"][0]["labels"] == {"a": "b"}
