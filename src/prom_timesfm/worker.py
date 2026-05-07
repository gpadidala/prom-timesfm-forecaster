"""Batch worker (CronJob entrypoint).

Loads ``targets.yaml`` and, for each target, runs the full pipeline::

    collect (PromQL range query)
        -> preprocess (resample, ffill, drop sparse)
        -> forecast  (TimesFM 2.5)
        -> write     (Pushgateway, 5-family schema)

Per-target failures are isolated: a single bad target does not abort the run.
The exit code is the count of failed targets (capped at 64) — Kubernetes
``CronJob`` policy + an alert on
``forecaster_target_last_success_timestamp_seconds`` handles surfacing.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass, field

from prom_timesfm import metrics as m
from prom_timesfm.collector import CollectorError, PromCollector
from prom_timesfm.config import ForecastTarget, Settings, load_targets
from prom_timesfm.model import Forecaster, TimesFMForecaster
from prom_timesfm.preprocessor import PreprocessConfig, Preprocessor
from prom_timesfm.tracing import tracer
from prom_timesfm.writer import PushgatewayWriter, WriterError

logger = logging.getLogger(__name__)


@dataclass
class TargetRunResult:
    name: str
    ok: bool
    n_series_in: int = 0
    n_series_out: int = 0
    samples_written: int = 0
    elapsed_seconds: float = 0.0
    error: str | None = None


@dataclass
class WorkerRunReport:
    """Aggregate report for a full worker invocation."""

    targets_total: int = 0
    targets_ok: int = 0
    targets_failed: int = 0
    elapsed_seconds: float = 0.0
    per_target: list[TargetRunResult] = field(default_factory=list)


class BatchWorker:
    """One pass over a list of forecast targets."""

    def __init__(
        self,
        settings: Settings,
        *,
        forecaster: Forecaster | None = None,
        collector: PromCollector | None = None,
        writer: PushgatewayWriter | None = None,
    ) -> None:
        self._settings = settings
        self._forecaster = forecaster or TimesFMForecaster(settings.model)
        self._collector = collector or PromCollector(settings.prometheus)
        self._writer = writer or PushgatewayWriter(settings.pushgateway)

    async def run_async(self, targets: Sequence[ForecastTarget]) -> WorkerRunReport:
        report = WorkerRunReport(targets_total=len(targets))
        t0 = time.perf_counter()
        # Warm once before processing the first target.
        try:
            self._forecaster.warm()
        except Exception as e:
            logger.exception("forecaster warm failed; continuing anyway: %s", e)

        for target in targets:
            result = await self._run_one(target)
            report.per_target.append(result)
            if result.ok:
                report.targets_ok += 1
            else:
                report.targets_failed += 1

        report.elapsed_seconds = time.perf_counter() - t0
        await self._collector.close()
        return report

    def run(self, targets: Sequence[ForecastTarget]) -> WorkerRunReport:
        """Sync entrypoint for ``python -m prom_timesfm worker``."""
        return asyncio.run(self.run_async(targets))

    # ------------------------------------------------------------------

    async def _run_one(self, target: ForecastTarget) -> TargetRunResult:
        out = TargetRunResult(name=target.name, ok=False)
        t0 = time.perf_counter()
        with tracer.start_as_current_span("forecast_target") as span:
            span.set_attribute("target", target.name)
            span.set_attribute("horizon", target.horizon)
            try:
                raw = await self._collector.query_range_async(target)
                out.n_series_in = len(raw)
                if not raw:
                    out.error = "no series matched query"
                    logger.warning("target %s: %s", target.name, out.error)
                    m.inference_errors_total.labels(target=target.name, kind="no_series").inc()
                    return out

                pre = Preprocessor(
                    PreprocessConfig(
                        step_seconds=target.step,
                        min_context=min(256, max(target.context // target.step // 2, 64)),
                    )
                )
                cleaned, pre_report = pre.process(raw)
                out.n_series_out = pre_report.output_series
                if not cleaned:
                    out.error = (
                        f"all series rejected by preprocessor "
                        f"(too_short={pre_report.dropped_too_short}, "
                        f"too_sparse={pre_report.dropped_too_sparse})"
                    )
                    logger.warning("target %s: %s", target.name, out.error)
                    m.inference_errors_total.labels(target=target.name, kind="preprocess").inc()
                    return out

                result = self._forecaster.forecast(cleaned, horizon=target.horizon)
                out.samples_written = self._writer.write(target.name, result)
                out.ok = True
                m.target_last_success_timestamp_seconds.labels(
                    target=target.name
                ).set_to_current_time()
                m.inference_series_total.labels(target=target.name).inc(out.n_series_out)
                logger.info(
                    "target %s ok: in=%d out=%d samples=%d horizon=%d",
                    target.name,
                    out.n_series_in,
                    out.n_series_out,
                    out.samples_written,
                    target.horizon,
                )
            except CollectorError as e:
                out.error = f"collector: {e}"
                logger.error("target %s collector failed: %s", target.name, e)
                m.inference_errors_total.labels(target=target.name, kind="collector").inc()
            except WriterError as e:
                out.error = f"writer: {e}"
                logger.error("target %s writer failed: %s", target.name, e)
                m.inference_errors_total.labels(target=target.name, kind="writer").inc()
            except Exception as e:
                out.error = f"unexpected: {e!r}"
                logger.exception("target %s unexpected failure", target.name)
                m.inference_errors_total.labels(target=target.name, kind="unexpected").inc()
            finally:
                out.elapsed_seconds = time.perf_counter() - t0
        return out


def run_from_settings(settings: Settings) -> WorkerRunReport:
    """One-shot helper: load targets from ``settings.targets_file`` and run."""
    targets = load_targets(settings.targets_file)
    if not targets:
        logger.warning("no targets defined in %s — exiting cleanly", settings.targets_file)
        return WorkerRunReport()
    worker = BatchWorker(settings)
    return worker.run(targets)
