from __future__ import annotations

import math
from typing import Any

import httpx
import pytest

from prom_timesfm.collector import CollectorError, PromCollector, _parse_matrix
from prom_timesfm.config import AuthConfig, ForecastTarget, PrometheusConfig


def _matrix_payload(values: list[tuple[int, float]], labels: dict[str, str]) -> dict[str, Any]:
    return {
        "status": "success",
        "data": {
            "resultType": "matrix",
            "result": [
                {"metric": labels, "values": [[ts, str(v)] for ts, v in values]},
            ],
        },
    }


@pytest.fixture
def target() -> ForecastTarget:
    return ForecastTarget(name="t", promql="up", context=300, step=60, horizon=5)


def _mock_transport(handler: Any) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_query_range_async_parses_matrix(target: ForecastTarget) -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["params"] = dict(request.url.params)
        return httpx.Response(
            200,
            json=_matrix_payload(
                [(1_700_000_000, 1.0), (1_700_000_060, 1.1), (1_700_000_120, 1.2)],
                {"service": "api"},
            ),
        )

    cfg = PrometheusConfig(url="http://prom.test:9090")
    client = httpx.AsyncClient(transport=_mock_transport(handler), base_url=cfg.url)
    async with PromCollector(cfg, client=client) as c:
        out = await c.query_range_async(target, end_time=1_700_000_100)
    assert len(out) == 1
    assert out[0].length == 3
    assert out[0].labels == {"service": "api"}
    # Verify query window math: end=1_700_000_120, context=300, step=60 -> start=1_700_000_120-300
    assert captured["params"]["start"] == str(1_700_000_100 - 300)
    assert captured["params"]["end"] == "1700000100"
    assert captured["params"]["step"] == "60"
    assert c.metrics.queries_total == 1
    assert c.metrics.series_total == 1


@pytest.mark.asyncio
async def test_query_range_4xx_does_not_retry(target: ForecastTarget) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(400, text="bad query")

    cfg = PrometheusConfig(url="http://prom.test:9090", max_retries=3)
    client = httpx.AsyncClient(transport=_mock_transport(handler), base_url=cfg.url)
    async with PromCollector(cfg, client=client) as c:
        with pytest.raises(CollectorError):
            await c.query_range_async(target, end_time=1_700_000_100)
    assert calls["n"] == 1  # 4xx is non-retryable


@pytest.mark.asyncio
async def test_query_range_5xx_retries_then_raises(target: ForecastTarget) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(503, text="upstream down")

    cfg = PrometheusConfig(url="http://prom.test:9090", max_retries=2)
    client = httpx.AsyncClient(transport=_mock_transport(handler), base_url=cfg.url)
    async with PromCollector(cfg, client=client) as c:
        with pytest.raises(CollectorError):
            await c.query_range_async(target, end_time=1_700_000_100)
    assert calls["n"] == 3  # 1 initial + 2 retries
    assert c.metrics.failures_total == 1
    assert c.metrics.target_failures == {"t": 1}


@pytest.mark.asyncio
async def test_bearer_auth_header_set(target: ForecastTarget) -> None:
    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["auth"] = request.headers.get("authorization", "")
        return httpx.Response(
            200, json=_matrix_payload([(1_700_000_120, 1.0)], {"a": "b"})
        )

    cfg = PrometheusConfig(
        url="http://prom.test:9090",
        auth=AuthConfig(type="bearer", token="sekret"),
    )
    # Build via PromCollector to exercise _make_client too — but inject mock transport
    # by overriding the client.
    base = PromCollector._make_client(cfg)
    client = httpx.AsyncClient(
        transport=_mock_transport(handler),
        base_url=cfg.url,
        headers=base.headers,
    )
    await base.aclose()
    async with PromCollector(cfg, client=client) as c:
        await c.query_range_async(target, end_time=1_700_000_100)
    assert captured["auth"] == "Bearer sekret"


@pytest.mark.asyncio
async def test_tenant_header_propagated(target: ForecastTarget) -> None:
    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["tenant"] = request.headers.get("x-scope-orgid", "")
        return httpx.Response(
            200, json=_matrix_payload([(1_700_000_120, 1.0)], {"a": "b"})
        )

    cfg = PrometheusConfig(
        url="http://prom.test:9090",
        tenant_header="X-Scope-OrgID",
        tenant_id="team-sre",
    )
    base = PromCollector._make_client(cfg)
    client = httpx.AsyncClient(
        transport=_mock_transport(handler),
        base_url=cfg.url,
        headers=base.headers,
    )
    await base.aclose()
    async with PromCollector(cfg, client=client) as c:
        await c.query_range_async(target, end_time=1_700_000_100)
    assert captured["tenant"] == "team-sre"


def test_parse_matrix_handles_nan_and_inf() -> None:
    payload = {
        "resultType": "matrix",
        "result": [
            {
                "metric": {"a": "b"},
                "values": [
                    [1, "NaN"],
                    [2, "+Inf"],
                    [3, "-Inf"],
                    [4, "1.5"],
                ],
            },
        ],
    }
    series = _parse_matrix(payload)
    assert len(series) == 1
    s = series[0]
    assert s.length == 4
    assert math.isnan(float(s.values[0]))
    assert math.isinf(float(s.values[1]))
    assert s.values[3] == pytest.approx(1.5)


def test_parse_matrix_skips_empty_result_vectors() -> None:
    payload = {
        "resultType": "matrix",
        "result": [
            {"metric": {"a": "b"}, "values": []},
            {"metric": {"a": "c"}, "values": [[1, "1.0"]]},
        ],
    }
    series = _parse_matrix(payload)
    assert [s.labels for s in series] == [{"a": "c"}]


def test_parse_matrix_rejects_non_matrix_type() -> None:
    with pytest.raises(CollectorError, match="matrix"):
        _parse_matrix({"resultType": "vector", "result": []})


def test_parse_matrix_strips_reserved_labels() -> None:
    payload = {
        "resultType": "matrix",
        "result": [
            {
                "metric": {"__name__": "up", "service": "api", "job": "x"},
                "values": [[1, "1"]],
            },
        ],
    }
    s = _parse_matrix(payload)
    assert s[0].labels == {"service": "api"}


# The sync wrapper (`PromCollector.query_range`) is a 1-liner around
# `asyncio.run(query_range_async(...))`; covered by integration tests where a
# fresh event loop is fine. Skipped here to keep unit tests fully event-loop
# isolated.
