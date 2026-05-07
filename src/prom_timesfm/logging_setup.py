"""Structured logging — structlog → JSON, single line per record (Loki-friendly).

Bridges stdlib ``logging`` so libraries (httpx, uvicorn, asyncio) use the same
JSON format. Required fields per record (spec §14): ``timestamp``, ``level``,
``event``, ``trace_id``, ``span_id``. Module / target labels are added by call
sites via ``logger.bind(target=...)``.
"""

from __future__ import annotations

import logging
import sys

import structlog


def configure(level: str = "INFO") -> None:
    """Wire structlog + stdlib logging to a single JSON handler on stderr.

    Idempotent — safe to call multiple times (uvicorn / pytest setup paths).
    """
    timestamper = structlog.processors.TimeStamper(fmt="iso", utc=True)

    shared_processors: list[structlog.types.Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        timestamper,
        _inject_otel_context,  # type: ignore[list-item]
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]

    structlog.configure(
        processors=[
            *shared_processors,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(_level_to_int(level)),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
        cache_logger_on_first_use=True,
    )

    # Bridge stdlib logging into structlog.
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared_processors,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.JSONRenderer(),
        ],
    )
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(formatter)
    root = logging.getLogger()
    # Replace any existing handlers — keeps test reruns clean.
    root.handlers = [handler]
    root.setLevel(_level_to_int(level))

    # Reduce uvicorn / httpx access spam unless DEBUG.
    if _level_to_int(level) > logging.DEBUG:
        for noisy in ("uvicorn.access", "httpx", "httpcore"):
            logging.getLogger(noisy).setLevel(logging.WARNING)


def _level_to_int(level: str) -> int:
    return logging.getLevelNamesMapping().get(level.upper(), logging.INFO)


def _inject_otel_context(
    _logger: object, _method: str, event_dict: dict[str, object]
) -> dict[str, object]:
    """Pull current span's trace_id / span_id into every log record (§14)."""
    try:
        from opentelemetry import trace  # noqa: PLC0415

        span = trace.get_current_span()
        ctx = span.get_span_context() if span else None
        if ctx and ctx.is_valid:
            event_dict.setdefault("trace_id", format(ctx.trace_id, "032x"))
            event_dict.setdefault("span_id", format(ctx.span_id, "016x"))
    except Exception:  # noqa: S110 — optional dep, never break logging
        pass
    return event_dict


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    """Return a bound structlog logger. ``name`` becomes the ``logger`` field."""
    return structlog.get_logger(name)  # type: ignore[no-any-return]
