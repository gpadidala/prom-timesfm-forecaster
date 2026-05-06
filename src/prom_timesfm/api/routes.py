"""HTTP routes for the inference service.

Endpoints (spec §11):

* ``GET  /healthz``                — 200 always (liveness)
* ``GET  /readyz``                 — 200 only when model is warmed
* ``GET  /metrics``                — Prometheus exposition
* ``POST /v1/forecast``            — single-target forecast
* ``POST /v1/forecast/batch``      — multi-target forecast
* ``GET  /mcp/tools``              — MCP tool descriptor (SENTINEL integration, §18)
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from prom_timesfm.api.schemas import (
    BatchForecastRequest,
    BatchForecastResponse,
    ForecastRequest,
    ForecastResponse,
    HealthResponse,
    SeriesForecast,
)
from prom_timesfm.collector import PromCollector
from prom_timesfm.config import ForecastTarget
from prom_timesfm.model import Forecaster, ForecastResult
from prom_timesfm.preprocessor import PreprocessConfig, Preprocessor

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Dependencies (injected from app.state in service.create_app)
# ---------------------------------------------------------------------------


def get_forecaster(request: Request) -> Forecaster:
    fc = getattr(request.app.state, "forecaster", None)
    if fc is None:
        raise HTTPException(503, detail="forecaster not initialised")
    return fc  # type: ignore[no-any-return]


def get_collector(request: Request) -> PromCollector:
    coll = getattr(request.app.state, "collector", None)
    if coll is None:
        raise HTTPException(503, detail="collector not initialised")
    return coll  # type: ignore[no-any-return]


def get_ready(request: Request) -> bool:
    return bool(getattr(request.app.state, "ready", False))


# ---------------------------------------------------------------------------
# Routers
# ---------------------------------------------------------------------------

router = APIRouter()


@router.get("/healthz", response_model=HealthResponse, tags=["health"])
async def healthz(request: Request) -> HealthResponse:
    """Liveness — always returns 200 unless the process is wedged."""
    fc = getattr(request.app.state, "forecaster", None)
    return HealthResponse(
        status="ok",
        model_loaded=fc is not None and getattr(fc, "_model", None) is not None,
        model_load_seconds=getattr(fc, "load_seconds", None) if fc else None,
    )


@router.get("/readyz", response_model=HealthResponse, tags=["health"])
async def readyz(
    request: Request, ready: Annotated[bool, Depends(get_ready)]
) -> HealthResponse:
    """Readiness — 200 only after model warm-up completes."""
    if not ready:
        raise HTTPException(503, detail="not ready: model warm-up incomplete")
    fc = request.app.state.forecaster
    return HealthResponse(
        status="ready",
        model_loaded=True,
        model_load_seconds=getattr(fc, "load_seconds", None),
    )


@router.get("/metrics", tags=["observability"])
async def metrics() -> Response:
    """Prometheus exposition. Phase 8 wires in the full RED+USE metric set."""
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


@router.post("/v1/forecast", response_model=ForecastResponse, tags=["forecast"])
async def forecast_single(
    body: ForecastRequest,
    forecaster: Annotated[Forecaster, Depends(get_forecaster)],
    collector: Annotated[PromCollector, Depends(get_collector)],
) -> ForecastResponse:
    """Run an ad-hoc single-target forecast and return the full envelope."""
    return await _do_forecast(body, forecaster, collector)


@router.post("/v1/forecast/batch", response_model=BatchForecastResponse, tags=["forecast"])
async def forecast_batch(
    body: BatchForecastRequest,
    forecaster: Annotated[Forecaster, Depends(get_forecaster)],
    collector: Annotated[PromCollector, Depends(get_collector)],
) -> BatchForecastResponse:
    """Run multiple named forecasts in one request. Items are processed sequentially.

    Note: TimesFM batches well within a single ``forecast()`` call but cross-target
    batching requires identical context/step shapes. We process per-item for safety.
    """
    results: dict[str, ForecastResponse] = {}
    for item in body.items:
        try:
            results[item.name] = await _do_forecast(item, forecaster, collector)
        except HTTPException as e:
            logger.warning("batch item %r failed: %s", item.name, e.detail)
            results[item.name] = ForecastResponse(
                generated_at=__import__("datetime").datetime.now(
                    tz=__import__("datetime").UTC
                ),
                horizon_steps=item.horizon_steps,
                step_seconds=item.step_seconds,
                series=[],
            )
    return BatchForecastResponse(results=results)


@router.get("/mcp/tools", tags=["mcp"])
async def mcp_tools() -> dict[str, object]:
    """MCP tool descriptor consumed by SENTINEL's reasoning loop (§18)."""
    return {
        "tools": [
            {
                "name": "forecast_metric",
                "description": (
                    "Forecast a Prometheus metric using TimesFM 2.5. Returns "
                    "p10/p50/p90 envelope per series for the next horizon_steps."
                ),
                "endpoint": "/v1/forecast",
                "method": "POST",
                "input_schema": ForecastRequest.model_json_schema(),
                "output_schema": ForecastResponse.model_json_schema(),
            },
        ],
    }


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------


async def _do_forecast(
    req: ForecastRequest,
    forecaster: Forecaster,
    collector: PromCollector,
) -> ForecastResponse:
    target = ForecastTarget(
        name="adhoc",
        promql=req.promql,
        by=req.by,
        context=req.context_seconds,
        step=req.step_seconds,
        horizon=req.horizon_steps,
        quantiles=req.quantiles,
    )
    raw = await collector.query_range_async(target)
    if not raw:
        raise HTTPException(404, detail="no series matched the query")

    pre = Preprocessor(
        PreprocessConfig(step_seconds=req.step_seconds, min_context=128)
    )
    cleaned, report = pre.process(raw)
    if not cleaned:
        raise HTTPException(
            422,
            detail=(
                f"all {report.input_series} series rejected by preprocessor "
                f"(too_short={report.dropped_too_short}, "
                f"too_sparse={report.dropped_too_sparse}); try a longer "
                "context_seconds or coarser step_seconds"
            ),
        )

    result = forecaster.forecast(cleaned, horizon=req.horizon_steps)
    return _to_response(result)


def _to_response(result: ForecastResult) -> ForecastResponse:
    point = result.point
    p10 = result.quantile("p10")
    p50 = result.quantile("p50")
    p90 = result.quantile("p90")
    series_out: list[SeriesForecast] = []
    for i, labels in enumerate(result.series_labels):
        series_out.append(
            SeriesForecast(
                labels=labels,
                point=[float(x) for x in point[i]],
                p10=[float(x) for x in p10[i]],
                p50=[float(x) for x in p50[i]],
                p90=[float(x) for x in p90[i]],
            )
        )
    return ForecastResponse(
        generated_at=result.generated_at,
        horizon_steps=result.horizon,
        step_seconds=result.step_seconds,
        series=series_out,
    )
