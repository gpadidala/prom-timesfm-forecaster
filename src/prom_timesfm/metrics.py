"""Internal RED + USE metrics surfaced on ``/metrics``.

The forecaster uses the same observability stack it serves (HC-10): every
counter/histogram below is named ``forecaster_*`` and lives on the default
Prometheus client registry, so a ``ServiceMonitor`` scrape Just Works.

Exported symbol set is intentionally small — call sites pass the metric in
directly rather than reaching through a layer of indirection.
"""

from __future__ import annotations

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

# ---------------------------------------------------------------------------
# HTTP (RED) — incremented by FastAPI middleware
# ---------------------------------------------------------------------------
http_requests_total = Counter(
    "forecaster_http_requests_total",
    "Total HTTP requests handled by the inference service",
    labelnames=("route", "method", "status"),
)

http_request_duration_seconds = Histogram(
    "forecaster_http_request_duration_seconds",
    "HTTP request latency",
    labelnames=("route", "method"),
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)

# ---------------------------------------------------------------------------
# Inference (RED) — incremented by model wrapper / worker
# ---------------------------------------------------------------------------
inference_duration_seconds = Histogram(
    "forecaster_inference_duration_seconds",
    "Time spent inside TimesFM forecast() per target",
    labelnames=("target",),
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120),
)

inference_series_total = Counter(
    "forecaster_inference_series_total",
    "Number of series fed to TimesFM (cumulative)",
    labelnames=("target",),
)

inference_errors_total = Counter(
    "forecaster_inference_errors_total",
    "Inference errors by kind",
    labelnames=("target", "kind"),
)

# ---------------------------------------------------------------------------
# Collector — incremented by PromCollector
# ---------------------------------------------------------------------------
collector_query_duration_seconds = Histogram(
    "forecaster_collector_query_duration_seconds",
    "PromQL query_range duration per target",
    labelnames=("target",),
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60),
)

# ---------------------------------------------------------------------------
# Writer — incremented by PushgatewayWriter
# ---------------------------------------------------------------------------
pushgateway_pushes_total = Counter(
    "forecaster_pushgateway_pushes_total",
    "Pushgateway push outcomes",
    labelnames=("target", "status"),
)

# ---------------------------------------------------------------------------
# Lifecycle / freshness (USE-ish)
# ---------------------------------------------------------------------------
model_load_seconds = Gauge(
    "forecaster_model_load_seconds",
    "Wall-clock seconds spent loading the TimesFM checkpoint at startup",
)

target_last_success_timestamp_seconds = Gauge(
    "forecaster_target_last_success_timestamp_seconds",
    "Unix time of the last successful forecast push per target",
    labelnames=("target",),
)


def render() -> tuple[bytes, str]:
    """Render metrics for the Prometheus exposition endpoint."""
    return generate_latest(), CONTENT_TYPE_LATEST
