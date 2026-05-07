"""Integration test: FastAPI service against real Prometheus.

Brings up the compose stack, seeds a metric, posts to /v1/forecast through
TestClient (with a real PromCollector pointed at the compose Prometheus),
and verifies a valid response shape.

Skipped automatically if docker compose isn't available.
"""

from __future__ import annotations

import time

import httpx
import pytest
from fastapi.testclient import TestClient

from prom_timesfm.collector import PromCollector
from prom_timesfm.config import (
    ModelConfig,
    PrometheusConfig,
    PushgatewayConfig,
    Settings,
)
from prom_timesfm.service import create_app
from tests.unit.conftest import FakeForecaster

pytestmark = pytest.mark.integration


def _seed_with_history(pushgateway_url: str, n_pushes: int = 30) -> None:
    """Push the same gauge `n_pushes` times so Prometheus accumulates samples."""
    for i in range(n_pushes):
        payload = (
            "# TYPE service_test_metric gauge\n"
            f'service_test_metric{{service="api"}} {1.0 + i * 0.01}\n'
        )
        httpx.post(
            f"{pushgateway_url}/metrics/job/seed_service",
            content=payload,
            headers={"Content-Type": "text/plain"},
            timeout=5.0,
        ).raise_for_status()
        time.sleep(0.5)


def test_v1_forecast_against_real_prometheus(compose_stack: dict[str, str]) -> None:
    prom = compose_stack["prometheus"]
    pg = compose_stack["pushgateway"]

    _seed_with_history(pg, n_pushes=20)
    # Wait for Prometheus to scrape the pushgateway at least a couple of times.
    time.sleep(15)

    settings = Settings(
        prometheus=PrometheusConfig(url=prom),
        pushgateway=PushgatewayConfig(url=pg.replace("http://", "")),
        model=ModelConfig(),
    )
    collector = PromCollector(settings.prometheus)
    app = create_app(
        settings, forecaster=FakeForecaster(), collector=collector, warm_on_startup=False
    )
    with TestClient(app) as c:
        r = c.post(
            "/v1/forecast",
            json={
                "promql": 'service_test_metric{service="api"}',
                "context_seconds": 600,
                "step_seconds": 15,
                "horizon_steps": 4,
            },
        )
        # Expect 200 if Prometheus accumulated enough; 422 if too few points yet.
        assert r.status_code in (200, 422), r.text
        if r.status_code == 200:
            body = r.json()
            assert body["horizon_steps"] == 4
            assert body["series"]
