"""Integration test: full batch worker against real Prom + Pushgateway.

Seeds the Pushgateway with synthetic time-series via remote-write-style
gauges (so they're scrapeable by Prometheus), runs the worker, and asserts
the forecast metric families appear back in the Pushgateway.

Run with::

    uv run pytest -m integration

Skipped automatically if docker compose isn't available.
"""

from __future__ import annotations

import time

import httpx
import pytest

from prom_timesfm.config import (
    ForecastTarget,
    ModelConfig,
    PrometheusConfig,
    PushgatewayConfig,
    Settings,
)
from prom_timesfm.worker import BatchWorker
from tests.unit.conftest import FakeForecaster

pytestmark = pytest.mark.integration


def _seed_synthetic_metric(pushgateway_url: str) -> None:
    """Push a synthetic series the worker can pull back via Prometheus."""
    payload = '# TYPE synthetic_metric gauge\nsynthetic_metric{service="api"} 1.0\n'
    httpx.post(
        f"{pushgateway_url}/metrics/job/seed",
        content=payload,
        headers={"Content-Type": "text/plain"},
        timeout=5.0,
    ).raise_for_status()


def _wait_for_metric_in_prometheus(prom_url: str, query: str, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = httpx.get(f"{prom_url}/api/v1/query", params={"query": query}, timeout=5.0)
        if r.status_code == 200 and r.json().get("data", {}).get("result"):
            return
        time.sleep(2.0)
    pytest.fail(f"Prometheus never saw query result for: {query}")


def test_worker_produces_forecast_metrics_in_pushgateway(compose_stack: dict[str, str]) -> None:
    prom = compose_stack["prometheus"]
    pg = compose_stack["pushgateway"]

    _seed_synthetic_metric(pg)
    _wait_for_metric_in_prometheus(prom, 'synthetic_metric{service="api"}')

    settings = Settings(
        prometheus=PrometheusConfig(url=prom),
        pushgateway=PushgatewayConfig(
            # prometheus_client wants host:port without scheme.
            url=pg.replace("http://", ""),
        ),
        model=ModelConfig(),
    )
    target = ForecastTarget(
        name="synthetic_metric",
        promql='synthetic_metric{service="api"}',
        by=["service"],
        context=300,
        step=15,
        horizon=4,
    )

    worker = BatchWorker(settings, forecaster=FakeForecaster())
    report = worker.run([target])

    assert report.targets_total == 1
    assert report.targets_ok == 1, report.per_target[0].error

    # Confirm the 5 metric families landed at the pushgateway.
    pg_metrics = httpx.get(f"{pg}/metrics", timeout=5.0).text
    for family in (
        "synthetic_metric_forecast",
        "synthetic_metric_forecast_p10",
        "synthetic_metric_forecast_p50",
        "synthetic_metric_forecast_p90",
        "synthetic_metric_forecast_generated_timestamp_seconds",
    ):
        assert family in pg_metrics, f"missing {family} in pushgateway exposition"

    # And the grouping key.
    assert 'forecaster="timesfm"' in pg_metrics
    assert "timesfm_synthetic_metric" in pg_metrics
