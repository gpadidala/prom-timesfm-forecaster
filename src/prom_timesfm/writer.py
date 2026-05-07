"""Pushgateway writer: emit the canonical 5-family forecast metric schema.

Per spec §10, for each declared target ``<name>`` we emit::

    <name>_forecast{forecast_offset_s, ...labels}                  Gauge
    <name>_forecast_p10{forecast_offset_s, ...labels}              Gauge
    <name>_forecast_p50{forecast_offset_s, ...labels}              Gauge
    <name>_forecast_p90{forecast_offset_s, ...labels}              Gauge
    <name>_forecast_generated_timestamp_seconds{...labels}         Gauge

Grouping key: ``{job="timesfm_<name>", forecaster="timesfm"}``.
Each push **replaces** prior samples for the group — the Pushgateway behavior.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from prometheus_client import CollectorRegistry, Gauge, push_to_gateway

from prom_timesfm import metrics as m
from prom_timesfm.config import PushgatewayConfig
from prom_timesfm.model import ForecastResult
from prom_timesfm.tracing import tracer

logger = logging.getLogger(__name__)

PushFn = Callable[..., None]
"""Signature compatible with ``prometheus_client.push_to_gateway``."""


class WriterError(Exception):
    """Raised on Pushgateway / remote-write failures."""


class PushgatewayWriter:
    """Writes a ``ForecastResult`` to a Prometheus Pushgateway.

    The five metric families are emitted as Prometheus ``Gauge``s on a fresh
    ``CollectorRegistry``. ``handler`` is injectable so tests can capture the
    push payload without an actual Pushgateway.
    """

    def __init__(
        self,
        config: PushgatewayConfig,
        *,
        push_fn: PushFn | None = None,
    ) -> None:
        self._cfg = config
        self._push_fn = push_fn or push_to_gateway

    def write(self, target_name: str, result: ForecastResult) -> int:
        """Push all five metric families for ``target_name``.

        Returns the number of samples written, mostly for tests/metrics.
        Re-raises any underlying push error wrapped as ``WriterError``.
        """
        registry = CollectorRegistry()
        label_keys = self._collect_label_keys(result)

        point_g = Gauge(
            f"{target_name}_forecast",
            f"Point (mean) forecast for {target_name}",
            labelnames=("forecast_offset_s", *label_keys),
            registry=registry,
        )
        quantile_gauges = {
            q: Gauge(
                f"{target_name}_forecast_{q}",
                f"{q.upper()} quantile forecast for {target_name}",
                labelnames=("forecast_offset_s", *label_keys),
                registry=registry,
            )
            for q in ("p10", "p50", "p90")
        }
        gen_g = Gauge(
            f"{target_name}_forecast_generated_timestamp_seconds",
            f"Unix time the forecast for {target_name} was produced",
            labelnames=label_keys,
            registry=registry,
        )

        gen_ts = result.generated_at.timestamp()
        samples = 0
        for s_idx, labels in enumerate(result.series_labels):
            label_values = tuple(labels.get(k, "") for k in label_keys)
            gen_g.labels(*label_values).set(gen_ts)
            for h_idx in range(result.horizon):
                offset = str((h_idx + 1) * result.step_seconds)
                point_g.labels(offset, *label_values).set(float(result.point[s_idx, h_idx]))
                for q, gauge in quantile_gauges.items():
                    val = float(result.quantile(q)[s_idx, h_idx])
                    gauge.labels(offset, *label_values).set(val)
                samples += 4  # point + 3 quantiles
            samples += 1  # generated_at

        grouping_key = {
            "forecaster": "timesfm",
        }
        job = f"{self._cfg.job_prefix}_{target_name}"
        handler = _make_auth_handler(self._cfg)
        with tracer.start_as_current_span("write") as span:
            span.set_attribute("target", target_name)
            span.set_attribute("samples", samples)
            try:
                if handler is None:
                    self._push_fn(
                        gateway=self._cfg.url,
                        job=job,
                        registry=registry,
                        grouping_key=grouping_key,
                    )
                else:
                    self._push_fn(
                        gateway=self._cfg.url,
                        job=job,
                        registry=registry,
                        grouping_key=grouping_key,
                        handler=handler,
                    )
            except Exception as e:
                m.pushgateway_pushes_total.labels(target=target_name, status="error").inc()
                raise WriterError(f"pushgateway push failed for {target_name!r}: {e}") from e
            m.pushgateway_pushes_total.labels(target=target_name, status="ok").inc()
        logger.info(
            "pushed %d samples to %s job=%s series=%d horizon=%d",
            samples,
            self._cfg.url,
            job,
            result.n_series,
            result.horizon,
        )
        return samples

    @staticmethod
    def _collect_label_keys(result: ForecastResult) -> tuple[str, ...]:
        """Stable label-key tuple, sorted, union across all series in the batch."""
        keys: set[str] = set()
        for labels in result.series_labels:
            keys.update(labels.keys())
        return tuple(sorted(keys))


_HandlerCallable = Callable[..., object]


def _make_auth_handler(cfg: PushgatewayConfig) -> _HandlerCallable | None:
    """Return a urllib handler for basic / bearer auth, or ``None``."""
    if cfg.auth.type == "basic" and cfg.auth.username and cfg.auth.password:
        from prometheus_client.exposition import basic_auth_handler  # noqa: PLC0415

        username = cfg.auth.username
        password = cfg.auth.password

        def handler(
            url: str,
            method: str,
            timeout: float | None,
            headers: list[tuple[str, str]],
            data: bytes,
        ) -> object:
            return basic_auth_handler(
                url,
                method,
                timeout,
                headers,
                data,
                username,
                password,
            )

        return handler
    return None
