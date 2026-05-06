"""Service-level tests: TestClient against an app built with FakeForecaster.

The collector is mocked at the httpx layer using ``httpx.MockTransport`` so we
exercise the full route → collector → preprocessor → fake-forecaster pipeline.
"""

from __future__ import annotations

from typing import Any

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

from .conftest import FakeForecaster


def _matrix_payload(n_series: int = 1, n_points: int = 200) -> dict[str, Any]:
    """Build a Prometheus query_range JSON payload with synthetic data."""
    result = []
    for s in range(n_series):
        values = [[1_700_000_000 + i * 60, str(1.0 + 0.01 * i)] for i in range(n_points)]
        result.append(
            {
                "metric": {"service": "api", "pod": f"api-{s}"},
                "values": values,
            }
        )
    return {"status": "success", "data": {"resultType": "matrix", "result": result}}


@pytest.fixture
def settings() -> Settings:
    return Settings(
        prometheus=PrometheusConfig(url="http://prom.test:9090"),
        pushgateway=PushgatewayConfig(url="pg.test:9091"),
        model=ModelConfig(),
    )


@pytest.fixture
def app_with_data(settings: Settings) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_matrix_payload(n_series=2, n_points=300))

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport, base_url=settings.prometheus.url)
    collector = PromCollector(settings.prometheus, client=client)
    forecaster = FakeForecaster()

    return create_app(
        settings,
        forecaster=forecaster,
        collector=collector,
        warm_on_startup=True,
    )


def test_healthz_returns_200(app_with_data: Any) -> None:
    with TestClient(app_with_data) as c:
        r = c.get("/healthz")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"


def test_readyz_after_warmup(app_with_data: Any) -> None:
    with TestClient(app_with_data) as c:
        r = c.get("/readyz")
        assert r.status_code == 200
        assert r.json()["status"] == "ready"


def test_metrics_exposes_prometheus_format(app_with_data: Any) -> None:
    with TestClient(app_with_data) as c:
        r = c.get("/metrics")
        assert r.status_code == 200
        assert "text/plain" in r.headers["content-type"]


def test_v1_forecast_happy_path(app_with_data: Any) -> None:
    with TestClient(app_with_data) as c:
        r = c.post(
            "/v1/forecast",
            json={
                "promql": "rate(http_requests_total{service=\"api\"}[5m])",
                "by": ["service", "pod"],
                "context_seconds": 18_000,
                "step_seconds": 60,
                "horizon_steps": 12,
            },
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["horizon_steps"] == 12
        assert body["step_seconds"] == 60
        assert len(body["series"]) == 2
        s0 = body["series"][0]
        assert set(s0.keys()) == {"labels", "point", "p10", "p50", "p90"}
        assert len(s0["point"]) == 12
        assert len(s0["p90"]) == 12


def test_v1_forecast_bad_promql_400(settings: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, text="parse error: unexpected EOF")

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport, base_url=settings.prometheus.url)
    collector = PromCollector(settings.prometheus, client=client)
    app = create_app(settings, forecaster=FakeForecaster(), collector=collector)
    with TestClient(app) as c:
        r = c.post("/v1/forecast", json={"promql": "garbage("})
        assert r.status_code == 502  # CollectorError -> bad gateway
        assert r.json()["error"] == "upstream_query_failed"


def test_v1_forecast_no_series_404(settings: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"status": "success", "data": {"resultType": "matrix", "result": []}}
        )

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport, base_url=settings.prometheus.url)
    collector = PromCollector(settings.prometheus, client=client)
    app = create_app(settings, forecaster=FakeForecaster(), collector=collector)
    with TestClient(app) as c:
        r = c.post("/v1/forecast", json={"promql": "up"})
        assert r.status_code == 404
        assert "no series" in r.json()["detail"]


def test_v1_forecast_short_series_422(settings: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        # Only 50 points — below preprocessor min_context (128).
        return httpx.Response(200, json=_matrix_payload(n_series=1, n_points=50))

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport, base_url=settings.prometheus.url)
    collector = PromCollector(settings.prometheus, client=client)
    app = create_app(settings, forecaster=FakeForecaster(), collector=collector)
    with TestClient(app) as c:
        r = c.post(
            "/v1/forecast",
            json={"promql": "up", "context_seconds": 3000, "step_seconds": 60},
        )
        assert r.status_code == 422
        assert "preprocessor" in r.json()["detail"]


def test_v1_forecast_batch(app_with_data: Any) -> None:
    with TestClient(app_with_data) as c:
        r = c.post(
            "/v1/forecast/batch",
            json={
                "items": [
                    {"name": "a", "promql": "up", "context_seconds": 18_000, "horizon_steps": 6},
                    {"name": "b", "promql": "up", "context_seconds": 18_000, "horizon_steps": 6},
                ]
            },
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert set(body["results"].keys()) == {"a", "b"}


def test_mcp_tools_descriptor(app_with_data: Any) -> None:
    with TestClient(app_with_data) as c:
        r = c.get("/mcp/tools")
        assert r.status_code == 200
        body = r.json()
        names = [t["name"] for t in body["tools"]]
        assert "forecast_metric" in names
        # Schema must be embedded so SENTINEL can render the tool.
        tool = body["tools"][0]
        assert "input_schema" in tool
        assert "output_schema" in tool
