"""OpenTelemetry tracing — OTLP/gRPC export to Tempo.

Span tree per forecast (spec §14):

    forecast_target  (worker/service entrypoint)
      └─ collect       attrs: target, n_series
      └─ preprocess    attrs: input_series, output_series
      └─ inference     attrs: n_series, context_max, horizon, device
      └─ write         attrs: target, samples

Modules import ``tracer`` and call ``tracer.start_as_current_span(...)``.
If tracing is disabled, a no-op tracer is returned and the API stays the same.
"""

from __future__ import annotations

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

from prom_timesfm import __version__
from prom_timesfm.config import TracingConfig

_state: dict[str, bool] = {"configured": False}


def configure(cfg: TracingConfig) -> None:
    """Set up the global TracerProvider. Idempotent."""
    if _state["configured"] or not cfg.enabled or not cfg.otlp_endpoint:
        return

    resource = Resource.create(
        {
            "service.name": cfg.service_name,
            "service.version": __version__,
            "service.namespace": "forecasting",
        }
    )
    sampler = ParentBased(TraceIdRatioBased(cfg.sample_ratio))
    provider = TracerProvider(resource=resource, sampler=sampler)
    exporter = OTLPSpanExporter(endpoint=cfg.otlp_endpoint, insecure=True)
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    _state["configured"] = True


def get_tracer(name: str = "prom-timesfm") -> trace.Tracer:
    """Return a tracer instance — no-op if ``configure`` never ran."""
    return trace.get_tracer(name, __version__)


# Convenience module-level tracer that respects whatever provider is active.
tracer = get_tracer()


def shutdown() -> None:
    """Flush the BatchSpanProcessor — call from service shutdown / worker exit."""
    provider = trace.get_tracer_provider()
    if hasattr(provider, "shutdown"):
        provider.shutdown()
