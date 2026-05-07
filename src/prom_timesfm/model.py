"""TimesFM 2.5 wrapper.

The ONLY supported checkpoint is ``google/timesfm-2.5-200m-pytorch`` (HC-1).
The 2.5 API is breaking from 2.0; we use it exactly as in spec §6:

    model = timesfm.TimesFM_2p5_200M_torch.from_pretrained(checkpoint)
    model.compile(timesfm.ForecastConfig(...))
    point, quantiles = model.forecast(horizon=H, inputs=[np.ndarray, ...])

* ``timesfm`` and ``torch`` are imported lazily so unit tests don't pull them.
* The model is loaded **once per process**.
* ``Forecaster`` is a Protocol — tests substitute ``FakeForecaster`` (defined
  in tests/unit/conftest.py).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

import numpy as np

from prom_timesfm import metrics as m
from prom_timesfm.collector import Series
from prom_timesfm.config import ModelConfig
from prom_timesfm.tracing import tracer

logger = logging.getLogger(__name__)

# TimesFM 2.5 returns quantile_forecast with shape (n_series, horizon, 10).
# Index 0 is the mean; indices 1..9 are the deciles p10..p90.
QUANTILE_INDICES: dict[str, int] = {
    "mean": 0,
    "p10": 1,
    "p20": 2,
    "p30": 3,
    "p40": 4,
    "p50": 5,
    "p60": 6,
    "p70": 7,
    "p80": 8,
    "p90": 9,
}


@dataclass
class ForecastResult:
    """Output of a single ``forecast()`` call.

    * ``point``     — shape (n_series, horizon), mean / point forecast
    * ``quantiles`` — shape (n_series, horizon, 10), full decile envelope
    * ``series_labels`` — order matches the first axis of ``point``
    * ``horizon``, ``step_seconds`` — recovered for the writer
    """

    point: np.ndarray
    quantiles: np.ndarray
    series_labels: list[dict[str, str]]
    horizon: int
    step_seconds: int
    generated_at: datetime

    @property
    def n_series(self) -> int:
        return int(self.point.shape[0])

    def quantile(self, name: str) -> np.ndarray:
        """Return one decile slice, e.g. ``result.quantile("p90")``."""
        if name not in QUANTILE_INDICES:
            raise KeyError(f"unknown quantile {name!r}; valid: {sorted(QUANTILE_INDICES)}")
        return self.quantiles[:, :, QUANTILE_INDICES[name]]


class Forecaster(Protocol):
    """Anything that maps (series, horizon) -> ForecastResult.

    Substitute with ``FakeForecaster`` in unit tests.
    """

    def warm(self) -> None: ...

    def forecast(self, series: Sequence[Series], horizon: int) -> ForecastResult: ...


class TimesFMForecaster:
    """Production TimesFM 2.5 wrapper. Loads the model once per process."""

    def __init__(self, config: ModelConfig) -> None:
        self._cfg = config
        self._model: Any | None = None
        self._device: Literal["cpu", "cuda"] = "cpu"
        self._load_seconds: float = 0.0

    @property
    def device(self) -> str:
        return self._device

    @property
    def load_seconds(self) -> float:
        return self._load_seconds

    def _ensure_loaded(self) -> Any:
        if self._model is not None:
            return self._model
        # Lazy: importing torch/timesfm is expensive (and may pull GPU runtimes).
        # mypy.ini silences missing imports for these modules.
        import timesfm  # noqa: PLC0415
        import torch  # noqa: PLC0415

        torch.set_float32_matmul_precision("high")
        self._device = self._select_device(torch)
        t0 = time.perf_counter()
        model = timesfm.TimesFM_2p5_200M_torch.from_pretrained(self._cfg.checkpoint)
        model.compile(
            timesfm.ForecastConfig(
                max_context=self._cfg.max_context,
                max_horizon=self._cfg.max_horizon,
                normalize_inputs=self._cfg.normalize_inputs,
                use_continuous_quantile_head=self._cfg.use_continuous_quantile_head,
                force_flip_invariance=self._cfg.force_flip_invariance,
                infer_is_positive=self._cfg.infer_is_positive,
                fix_quantile_crossing=self._cfg.fix_quantile_crossing,
            )
        )
        self._load_seconds = time.perf_counter() - t0
        self._model = model
        m.model_load_seconds.set(self._load_seconds)
        logger.info(
            "loaded TimesFM 2.5 (%s) on %s in %.2fs",
            self._cfg.checkpoint,
            self._device,
            self._load_seconds,
        )
        return model

    def _select_device(self, torch: Any) -> Literal["cpu", "cuda"]:
        choice = self._cfg.device
        if choice == "cuda":
            return "cuda"
        if choice == "cpu":
            return "cpu"
        return "cuda" if torch.cuda.is_available() else "cpu"

    def warm(self) -> None:
        """Run a 1-series dummy forecast so the first real call is fast."""
        model = self._ensure_loaded()
        dummy = np.linspace(0.0, 1.0, num=max(self._cfg.max_context // 8, 64), dtype=np.float32)
        model.forecast(horizon=8, inputs=[dummy])

    def forecast(self, series: Sequence[Series], horizon: int) -> ForecastResult:
        if not series:
            raise ValueError("forecast() called with empty series list")
        if horizon < 1 or horizon > self._cfg.max_horizon:
            raise ValueError(f"horizon {horizon} out of range (1, {self._cfg.max_horizon}]")
        model = self._ensure_loaded()

        with tracer.start_as_current_span("inference") as span:
            span.set_attribute("n_series", len(series))
            span.set_attribute("horizon", horizon)
            span.set_attribute("context_max", self._cfg.max_context)
            span.set_attribute("device", self._device)
            t0 = time.perf_counter()
            inputs = [self._prepare_input(s) for s in series]
            point, quantile = model.forecast(horizon=horizon, inputs=inputs)
            elapsed = time.perf_counter() - t0
            m.inference_duration_seconds.labels(target="adhoc").observe(elapsed)
            m.inference_series_total.labels(target="adhoc").inc(len(series))
            point = np.asarray(point, dtype=np.float32)
            quantile = np.asarray(quantile, dtype=np.float32)

        # Recover step from the first series (collector guarantees uniform step).
        step = self._infer_step(series[0])

        return ForecastResult(
            point=point,
            quantiles=quantile,
            series_labels=[dict(s.labels) for s in series],
            horizon=horizon,
            step_seconds=step,
            generated_at=datetime.now(tz=UTC),
        )

    def _prepare_input(self, s: Series) -> np.ndarray:
        if s.length == 0:
            raise ValueError(f"series with labels {s.labels} is empty")
        # TimesFM normalises internally; we just truncate to max_context.
        arr = s.values.astype(np.float32, copy=False)
        if arr.shape[0] > self._cfg.max_context:
            arr = arr[-self._cfg.max_context :]
        return arr

    @staticmethod
    def _infer_step(s: Series) -> int:
        if s.length < 2:
            return 0
        diffs = np.diff(s.timestamps)
        return int(diffs[0])
