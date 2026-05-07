"""Shared fixtures and the FakeForecaster used in place of real TimesFM."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

import numpy as np
import pytest

from prom_timesfm.collector import Series
from prom_timesfm.config import (
    ForecastTarget,
    ModelConfig,
    PrometheusConfig,
    PushgatewayConfig,
    Settings,
)
from prom_timesfm.model import ForecastResult


def make_series(
    *,
    n_points: int = 512,
    step_seconds: int = 60,
    start: int = 1_700_000_000,
    labels: dict[str, str] | None = None,
    base: float = 1.0,
    amplitude: float = 0.5,
    noise: float = 0.0,
    seed: int = 7,
) -> Series:
    """Synthetic series: ``base + amplitude*sin + noise``. Deterministic per seed."""
    rng = np.random.default_rng(seed)
    ts = np.arange(start, start + n_points * step_seconds, step_seconds, dtype=np.int64)
    t = np.linspace(0.0, 4 * np.pi, num=n_points, dtype=np.float32)
    vals = base + amplitude * np.sin(t)
    if noise > 0:
        vals = vals + rng.normal(0.0, noise, size=n_points).astype(np.float32)
    return Series(
        labels=labels or {"service": "api", "pod": "api-0"},
        timestamps=ts,
        values=vals.astype(np.float32),
    )


class FakeForecaster:
    """Deterministic stand-in for TimesFMForecaster in unit tests.

    For each input series, returns a ``horizon``-long projection equal to the
    last observed value (point) with a fixed ±10% band (quantiles).
    """

    def __init__(self, *, step_seconds: int = 60) -> None:
        self.warmed = False
        self.calls = 0
        self._step_seconds = step_seconds

    def warm(self) -> None:
        self.warmed = True

    def forecast(self, series: Sequence[Series], horizon: int) -> ForecastResult:
        self.calls += 1
        if not series:
            raise ValueError("empty input")
        n = len(series)
        last = np.array([float(s.values[-1]) for s in series], dtype=np.float32)
        point = np.broadcast_to(last[:, None], (n, horizon)).copy()
        # Build a quantile cube where index 0=mean and 1..9 are p10..p90.
        quantiles = np.zeros((n, horizon, 10), dtype=np.float32)
        quantiles[:, :, 0] = point  # mean
        for i, factor in enumerate(
            [-0.10, -0.08, -0.05, -0.02, 0.0, 0.02, 0.05, 0.08, 0.10], start=1
        ):
            quantiles[:, :, i] = point * (1.0 + factor)
        return ForecastResult(
            point=point,
            quantiles=quantiles,
            series_labels=[dict(s.labels) for s in series],
            horizon=horizon,
            step_seconds=self._step_seconds,
            generated_at=datetime(2026, 5, 6, 12, 0, 0, tzinfo=UTC),
        )


@pytest.fixture
def fake_forecaster() -> FakeForecaster:
    return FakeForecaster()


@pytest.fixture
def sample_series() -> list[Series]:
    return [make_series(labels={"service": "api", "pod": f"api-{i}"}, seed=i) for i in range(3)]


@pytest.fixture
def sample_target() -> ForecastTarget:
    return ForecastTarget(
        name="api_qps",
        promql='rate(http_requests_total{service="api"}[5m])',
        by=["service", "pod"],
        context=86_400,
        step=60,
        horizon=12,
    )


@pytest.fixture
def sample_settings() -> Settings:
    return Settings(
        prometheus=PrometheusConfig(url="http://prom.test:9090"),
        pushgateway=PushgatewayConfig(url="pushgateway.test:9091"),
        model=ModelConfig(),
    )
