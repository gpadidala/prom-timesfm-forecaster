"""End-to-end worker test using FakeForecaster + httpx.MockTransport + capture writer.

Replicates the Phase 3 acceptance ('worker against compose stack produces forecast
metrics in pushgateway') without touching the network: the writer's ``push_fn`` is
captured and verified to receive the correct registry contents.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from prom_timesfm.collector import PromCollector
from prom_timesfm.config import (
    ForecastTarget,
    ModelConfig,
    PrometheusConfig,
    PushgatewayConfig,
    Settings,
)
from prom_timesfm.worker import BatchWorker, TargetRunResult
from prom_timesfm.writer import PushgatewayWriter

from .conftest import FakeForecaster


def _matrix_payload(n_series: int, n_points: int) -> dict[str, Any]:
    result = []
    for s in range(n_series):
        values = [[1_700_000_000 + i * 60, str(1.0 + 0.001 * i)] for i in range(n_points)]
        result.append({"metric": {"service": "api", "pod": f"api-{s}"}, "values": values})
    return {"status": "success", "data": {"resultType": "matrix", "result": result}}


@pytest.fixture
def settings() -> Settings:
    return Settings(
        prometheus=PrometheusConfig(url="http://prom.test:9090"),
        pushgateway=PushgatewayConfig(url="pg.test:9091"),
        model=ModelConfig(),
    )


@pytest.fixture
def captured_pushes() -> list[dict[str, Any]]:
    return []


@pytest.fixture
def writer_with_capture(
    settings: Settings, captured_pushes: list[dict[str, Any]]
) -> PushgatewayWriter:
    def capture(**kwargs: Any) -> None:
        captured_pushes.append(
            {
                "gateway": kwargs.get("gateway"),
                "job": kwargs.get("job"),
                "grouping_key": kwargs.get("grouping_key"),
                "metric_names": [m.name for m in kwargs["registry"].collect()],
            }
        )

    return PushgatewayWriter(settings.pushgateway, push_fn=capture)


@pytest.fixture
def collector_with_data(settings: Settings) -> PromCollector:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_matrix_payload(n_series=2, n_points=600))

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport, base_url=settings.prometheus.url)
    return PromCollector(settings.prometheus, client=client)


@pytest.mark.asyncio
async def test_worker_happy_path_emits_five_families(
    settings: Settings,
    collector_with_data: PromCollector,
    writer_with_capture: PushgatewayWriter,
    captured_pushes: list[dict[str, Any]],
) -> None:
    target = ForecastTarget(
        name="api_qps",
        promql="rate(http_requests_total[5m])",
        by=["service", "pod"],
        context=18_000,
        step=60,
        horizon=12,
    )
    worker = BatchWorker(
        settings,
        forecaster=FakeForecaster(),
        collector=collector_with_data,
        writer=writer_with_capture,
    )
    report = await worker.run_async([target])

    assert report.targets_total == 1
    assert report.targets_ok == 1
    assert report.targets_failed == 0
    r = report.per_target[0]
    assert r.ok
    assert r.n_series_in == 2
    assert r.n_series_out == 2
    assert r.samples_written > 0

    # Verify the canonical 5 metric families landed on the pushgateway.
    assert len(captured_pushes) == 1
    push = captured_pushes[0]
    assert push["job"] == "timesfm_api_qps"
    assert push["grouping_key"] == {"forecaster": "timesfm"}
    expected_families = {
        "api_qps_forecast",
        "api_qps_forecast_p10",
        "api_qps_forecast_p50",
        "api_qps_forecast_p90",
        "api_qps_forecast_generated_timestamp_seconds",
    }
    assert expected_families.issubset(set(push["metric_names"]))


@pytest.mark.asyncio
async def test_worker_isolates_per_target_failures(
    settings: Settings, writer_with_capture: PushgatewayWriter
) -> None:
    """One bad target must not abort the run; siblings continue."""

    def handler(request: httpx.Request) -> httpx.Response:
        # Inspect the query to decide which response to give.
        q = request.url.params.get("query", "")
        if "broken" in q:
            return httpx.Response(500, text="boom")
        return httpx.Response(200, json=_matrix_payload(n_series=1, n_points=500))

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport, base_url=settings.prometheus.url)
    collector = PromCollector(settings.prometheus, client=client)
    worker = BatchWorker(
        settings,
        forecaster=FakeForecaster(),
        collector=collector,
        writer=writer_with_capture,
    )
    report = await worker.run_async(
        [
            ForecastTarget(name="ok_one", promql="up", context=18_000, step=60, horizon=6),
            ForecastTarget(name="bad_one", promql="broken", context=18_000, step=60, horizon=6),
            ForecastTarget(name="ok_two", promql="up", context=18_000, step=60, horizon=6),
        ]
    )
    assert report.targets_total == 3
    assert report.targets_ok == 2
    assert report.targets_failed == 1
    failed = next(r for r in report.per_target if r.name == "bad_one")
    assert not failed.ok
    assert failed.error is not None
    assert "collector" in failed.error.lower()


@pytest.mark.asyncio
async def test_worker_handles_empty_query_result(
    settings: Settings, writer_with_capture: PushgatewayWriter
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"status": "success", "data": {"resultType": "matrix", "result": []}}
        )

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport, base_url=settings.prometheus.url)
    collector = PromCollector(settings.prometheus, client=client)
    worker = BatchWorker(
        settings,
        forecaster=FakeForecaster(),
        collector=collector,
        writer=writer_with_capture,
    )
    report = await worker.run_async(
        [ForecastTarget(name="x", promql="up", context=18_000, step=60, horizon=6)]
    )
    assert report.targets_failed == 1
    r: TargetRunResult = report.per_target[0]
    assert "no series" in (r.error or "")


@pytest.mark.asyncio
async def test_worker_handles_too_short_series(
    settings: Settings, writer_with_capture: PushgatewayWriter
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_matrix_payload(n_series=1, n_points=20))

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport, base_url=settings.prometheus.url)
    collector = PromCollector(settings.prometheus, client=client)
    worker = BatchWorker(
        settings,
        forecaster=FakeForecaster(),
        collector=collector,
        writer=writer_with_capture,
    )
    report = await worker.run_async(
        [ForecastTarget(name="x", promql="up", context=1800, step=60, horizon=6)]
    )
    assert report.targets_failed == 1
    assert "preprocessor" in (report.per_target[0].error or "")
