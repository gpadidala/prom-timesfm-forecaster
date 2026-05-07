"""FastAPI inference service entrypoint.

``app`` is the module-level ASGI app uvicorn imports::

    uvicorn prom_timesfm.service:app --host 0.0.0.0 --port 8080

The ``create_app`` factory builds a fresh app — useful for tests where the
``Forecaster`` and ``PromCollector`` are injected directly.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from starlette.middleware.base import BaseHTTPMiddleware

from prom_timesfm import __version__, logging_setup, metrics as m, tracing
from prom_timesfm.api.routes import router as api_router
from prom_timesfm.collector import CollectorError, PromCollector
from prom_timesfm.config import Settings, load_settings
from prom_timesfm.model import Forecaster, TimesFMForecaster
from prom_timesfm.writer import WriterError

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    *,
    forecaster: Forecaster | None = None,
    collector: PromCollector | None = None,
    warm_on_startup: bool = True,
) -> FastAPI:
    """Build a fresh FastAPI app with state-injected dependencies.

    Tests pass ``forecaster=FakeForecaster()`` and ``collector`` mocks. Production
    leaves them None and the lifespan instantiates real ones from ``settings``.
    """
    if settings is None:
        settings = _load_settings_or_die()

    logging_setup.configure(settings.log_level)
    tracing.configure(settings.tracing)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.settings = settings
        app.state.forecaster = forecaster or TimesFMForecaster(settings.model)
        app.state.collector = collector or PromCollector(settings.prometheus)
        app.state.ready = False
        if warm_on_startup:
            try:
                logger.info("warming model checkpoint=%s", settings.model.checkpoint)
                app.state.forecaster.warm()
                app.state.ready = True
                logger.info("model warm; ready=true")
            except Exception:
                logger.exception("model warm-up failed; service stays not-ready")
                # Stay not-ready; readyz will 503 until operator restarts.
        else:
            app.state.ready = True
        try:
            yield
        finally:
            coll = getattr(app.state, "collector", None)
            if coll is not None:
                await coll.close()

    app = FastAPI(
        title="prom-timesfm-forecaster",
        version=__version__,
        description=(
            "Prometheus + TimesFM 2.5 forecasting platform. Pull SRE metrics, "
            "produce probabilistic forecasts, alert on band breaches."
        ),
        lifespan=lifespan,
    )
    app.add_middleware(_RedMetricsMiddleware)

    @app.exception_handler(CollectorError)
    async def _collector_error(_req: Request, exc: CollectorError) -> JSONResponse:
        # Upstream Prometheus / Mimir failure — bad gateway, not our bug.
        return JSONResponse(
            status_code=502,
            content={"error": "upstream_query_failed", "detail": str(exc)},
        )

    @app.exception_handler(WriterError)
    async def _writer_error(_req: Request, exc: WriterError) -> JSONResponse:
        return JSONResponse(
            status_code=502,
            content={"error": "pushgateway_write_failed", "detail": str(exc)},
        )

    app.include_router(api_router)
    return app


class _RedMetricsMiddleware(BaseHTTPMiddleware):
    """Increment forecaster_http_* on every request.

    Uses ``request.scope['route'].path`` (FastAPI populates this after routing)
    so metric cardinality stays bounded — never the raw URL.
    """

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        t0 = time.perf_counter()
        response = await call_next(request)
        elapsed = time.perf_counter() - t0
        route_obj = request.scope.get("route")
        route = getattr(route_obj, "path", request.url.path)
        method = request.method
        status = str(response.status_code)
        m.http_requests_total.labels(route=route, method=method, status=status).inc()
        m.http_request_duration_seconds.labels(route=route, method=method).observe(elapsed)
        return response


def _load_settings_or_die() -> Settings:
    """Load settings from env + optional ``PROM_TIMESFM_CONFIG`` YAML path."""
    yaml_path = os.environ.get("PROM_TIMESFM_CONFIG")
    return load_settings(yaml_path) if yaml_path else load_settings()


# Module-level app for `uvicorn prom_timesfm.service:app`.
# Wrapped in a try so import succeeds in test environments without env vars.
try:
    app = create_app()
except Exception:  # pragma: no cover - import-time fallback for test/import contexts
    logger.exception("failed to build app at import time; use create_app() explicitly")
    app = FastAPI(title="prom-timesfm-forecaster (uninitialised)")
