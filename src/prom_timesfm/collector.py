"""PromQL range-query collector.

Pulls time-series via the Prometheus / Mimir / VictoriaMetrics ``query_range``
HTTP API and converts each result vector into a ``Series``.

Design choices:

* Async core (``query_range_async``) with a thin sync wrapper for the worker.
* Auth pluggable via ``config.AuthConfig`` (bearer / basic / workload identity).
* Per-series fetch failures are logged and skipped — never abort the batch.
* Retries with exponential backoff via ``tenacity``.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
import numpy as np
from tenacity import (
    AsyncRetrying,
    RetryError,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from prom_timesfm import metrics as m
from prom_timesfm.config import ForecastTarget, PrometheusConfig
from prom_timesfm.tracing import tracer
from prom_timesfm.util.labels import filter_external_labels, sort_labels
from prom_timesfm.util.timegrid import align_down, now_utc_seconds


@dataclass
class Series:
    """A single time-series: aligned, ordered, validated.

    ``timestamps`` is monotonic increasing int64 unix seconds.
    ``values`` is float32 with possible ``NaN`` for missing points.
    ``labels`` is the Prometheus label set (with reserved labels stripped).
    """

    labels: dict[str, str]
    timestamps: np.ndarray  # int64
    values: np.ndarray  # float32

    def __post_init__(self) -> None:
        if self.timestamps.dtype != np.int64:
            self.timestamps = self.timestamps.astype(np.int64)
        if self.values.dtype != np.float32:
            self.values = self.values.astype(np.float32)
        if self.timestamps.shape != self.values.shape:
            raise ValueError(f"timestamps {self.timestamps.shape} != values {self.values.shape}")
        self.labels = sort_labels(self.labels)

    @property
    def length(self) -> int:
        return int(self.timestamps.shape[0])


@dataclass
class CollectorMetrics:
    """In-memory counters surfaced to the metrics module by the caller."""

    queries_total: int = 0
    failures_total: int = 0
    series_total: int = 0
    elapsed_seconds: float = 0.0
    target_failures: dict[str, int] = field(default_factory=dict)


class CollectorError(Exception):
    """Raised on unrecoverable collector failures (config/auth)."""


class PromCollector:
    """Async-first Prometheus / Mimir range-query client.

    Use ``async with PromCollector(cfg) as c:`` from async code, or ``run_sync``
    from the worker.
    """

    def __init__(
        self,
        config: PrometheusConfig,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._cfg = config
        self._owns_client = client is None
        self._client = client or self._make_client(config)
        self.metrics = CollectorMetrics()

    @staticmethod
    def _make_client(cfg: PrometheusConfig) -> httpx.AsyncClient:
        headers: dict[str, str] = {"User-Agent": "prom-timesfm/0.1"}
        if cfg.tenant_header and cfg.tenant_id:
            headers[cfg.tenant_header] = cfg.tenant_id
        auth: httpx.Auth | None = None
        if cfg.auth.type == "bearer" and cfg.auth.token:
            headers["Authorization"] = f"Bearer {cfg.auth.token}"
        elif cfg.auth.type == "basic" and cfg.auth.username and cfg.auth.password:
            auth = httpx.BasicAuth(cfg.auth.username, cfg.auth.password)
        return httpx.AsyncClient(
            base_url=cfg.url.rstrip("/"),
            timeout=cfg.timeout_seconds,
            headers=headers,
            auth=auth,
        )

    async def __aenter__(self) -> PromCollector:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def query_range_async(
        self,
        target: ForecastTarget,
        end_time: int | None = None,
    ) -> list[Series]:
        """Pull ``target.context`` seconds of history at ``target.step`` cadence.

        ``end_time`` defaults to "now, aligned down to step". Returns one
        ``Series`` per result vector; the empty list signals "no data" (logged
        by caller).
        """
        end = end_time if end_time is not None else now_utc_seconds()
        end = align_down(end, target.step)
        start = end - target.context
        params = {
            "query": target.promql,
            "start": str(start),
            "end": str(end),
            "step": str(target.step),
        }
        with tracer.start_as_current_span("collect") as span:
            span.set_attribute("target", target.name)
            span.set_attribute("step_seconds", target.step)
            span.set_attribute("context_seconds", target.context)
            t0 = time.perf_counter()
            try:
                data = await self._request_with_retries(params)
            except RetryError as e:
                self.metrics.failures_total += 1
                self.metrics.target_failures[target.name] = (
                    self.metrics.target_failures.get(target.name, 0) + 1
                )
                m.collector_query_duration_seconds.labels(target=target.name).observe(
                    time.perf_counter() - t0
                )
                raise CollectorError(
                    f"target {target.name!r}: query_range failed after retries: {e}"
                ) from e
            elapsed = time.perf_counter() - t0
            m.collector_query_duration_seconds.labels(target=target.name).observe(elapsed)
            self.metrics.queries_total += 1
            series = _parse_matrix(data)
            self.metrics.series_total += len(series)
            span.set_attribute("n_series", len(series))
        return series

    def query_range(
        self,
        target: ForecastTarget,
        end_time: int | None = None,
    ) -> list[Series]:
        """Synchronous wrapper for the worker. Spins a fresh event loop."""
        return asyncio.run(self.query_range_async(target, end_time))

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    async def _request_with_retries(self, params: dict[str, str]) -> dict[str, Any]:
        attempts = max(self._cfg.max_retries + 1, 1)
        retry_policy = AsyncRetrying(
            stop=stop_after_attempt(attempts),
            wait=wait_exponential(multiplier=0.25, min=0.25, max=4.0),
            retry=retry_if_exception_type(
                (httpx.TransportError, httpx.HTTPStatusError, asyncio.TimeoutError)
            ),
            reraise=False,
        )
        async for attempt in retry_policy:
            with attempt:
                resp = await self._client.get("/api/v1/query_range", params=params)
                if resp.status_code >= 500:
                    resp.raise_for_status()
                if resp.status_code == 429:
                    resp.raise_for_status()
                if resp.status_code >= 400:
                    # 4xx (other than 429) is a config error — don't retry.
                    raise CollectorError(
                        f"prometheus returned {resp.status_code}: {resp.text[:200]}"
                    )
                payload = resp.json()
        if payload.get("status") != "success":
            raise CollectorError(f"prometheus error: {payload.get('error', 'unknown')}")
        data: dict[str, Any] = payload["data"]
        return data


def _parse_matrix(data: dict[str, Any]) -> list[Series]:
    """Convert a ``data`` block of resultType=matrix into ``Series`` objects."""
    if data.get("resultType") != "matrix":
        # query_range always returns matrix; instant queries unsupported.
        raise CollectorError(f"expected resultType=matrix, got {data.get('resultType')!r}")
    out: list[Series] = []
    for item in data.get("result", []):
        labels = filter_external_labels(item.get("metric", {}))
        raw = item.get("values", [])
        if not raw:
            continue
        ts = np.fromiter((int(p[0]) for p in raw), dtype=np.int64, count=len(raw))
        vals = np.fromiter((_to_float(p[1]) for p in raw), dtype=np.float32, count=len(raw))
        out.append(Series(labels=labels, timestamps=ts, values=vals))
    return out


def _to_float(v: str | float | int) -> float:
    if isinstance(v, str):
        # Prometheus emits "NaN", "+Inf", "-Inf" as bare strings.
        if v in ("NaN", "nan"):
            return float("nan")
        return float(v)
    return float(v)
