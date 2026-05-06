from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import numpy as np
import pytest
from prometheus_client import CollectorRegistry

from prom_timesfm.config import AuthConfig, PushgatewayConfig
from prom_timesfm.model import ForecastResult
from prom_timesfm.writer import PushgatewayWriter, WriterError


def _result(n: int = 2, horizon: int = 3, step: int = 60) -> ForecastResult:
    point = np.arange(n * horizon, dtype=np.float32).reshape(n, horizon)
    quantiles = np.zeros((n, horizon, 10), dtype=np.float32)
    for i in range(10):
        quantiles[:, :, i] = i * np.ones((n, horizon))
    return ForecastResult(
        point=point,
        quantiles=quantiles,
        series_labels=[{"service": "api", "pod": f"api-{i}"} for i in range(n)],
        horizon=horizon,
        step_seconds=step,
        generated_at=datetime(2026, 5, 6, 12, 0, 0, tzinfo=UTC),
    )


class _Capture:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(
        self,
        gateway: str,
        job: str,
        registry: CollectorRegistry,
        grouping_key: dict[str, str] | None = None,
        handler: Any = None,
    ) -> None:
        # Snapshot all metric families seen on the registry.
        names = [m.name for m in registry.collect()]
        self.calls.append(
            {
                "gateway": gateway,
                "job": job,
                "grouping_key": grouping_key,
                "handler": handler,
                "metric_names": names,
            }
        )


def test_writes_five_metric_families() -> None:
    cap = _Capture()
    cfg = PushgatewayConfig(url="pushgateway.test:9091")
    w = PushgatewayWriter(cfg, push_fn=cap)
    samples = w.write("api_qps", _result())

    assert len(cap.calls) == 1
    call = cap.calls[0]
    assert call["gateway"] == "pushgateway.test:9091"
    assert call["job"] == "timesfm_api_qps"
    assert call["grouping_key"] == {"forecaster": "timesfm"}

    expected = {
        "api_qps_forecast",
        "api_qps_forecast_p10",
        "api_qps_forecast_p50",
        "api_qps_forecast_p90",
        "api_qps_forecast_generated_timestamp_seconds",
    }
    assert expected.issubset(set(call["metric_names"]))
    # n=2 series, horizon=3 -> per series: 3*(point+3 quantiles)+1 generated = 13. Two series = 26.
    assert samples == 26


def test_job_prefix_respected() -> None:
    cap = _Capture()
    cfg = PushgatewayConfig(url="pg:9091", job_prefix="myorg")
    PushgatewayWriter(cfg, push_fn=cap).write("cpu", _result(n=1, horizon=2))
    assert cap.calls[0]["job"] == "myorg_cpu"


def test_label_keys_are_union_across_series() -> None:
    cap = _Capture()
    res = _result(n=2)
    res.series_labels = [{"service": "api"}, {"service": "api", "pod": "x"}]
    PushgatewayWriter(PushgatewayConfig(url="pg:9091"), push_fn=cap).write("t", res)
    # We can't easily assert label values from outside, but ensuring the call
    # succeeded means missing-label rendering didn't blow up.
    assert len(cap.calls) == 1


def test_push_failure_wrapped_as_writer_error() -> None:
    def boom(**_kwargs: Any) -> None:
        raise RuntimeError("network down")

    w = PushgatewayWriter(PushgatewayConfig(url="pg:9091"), push_fn=boom)
    with pytest.raises(WriterError, match="network down"):
        w.write("t", _result())


def test_basic_auth_handler_constructed() -> None:
    cap = _Capture()
    cfg = PushgatewayConfig(
        url="pg:9091",
        auth=AuthConfig(type="basic", username="u", password="p"),
    )
    PushgatewayWriter(cfg, push_fn=cap).write("t", _result())
    assert cap.calls[0]["handler"] is not None  # callable handler injected


def test_no_auth_handler_when_auth_is_none() -> None:
    cap = _Capture()
    cfg = PushgatewayConfig(url="pg:9091")  # auth defaults to none
    PushgatewayWriter(cfg, push_fn=cap).write("t", _result())
    assert cap.calls[0]["handler"] is None
