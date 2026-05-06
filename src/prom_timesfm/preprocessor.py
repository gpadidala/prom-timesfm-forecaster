"""Resample, gap-fill, and quality-filter raw collector output.

Hard constraints (spec §8):

* Resample to the configured step using mean aggregation.
* Forward-fill gaps up to ``ffill_max_steps`` points.
* Drop series whose missing-data ratio exceeds ``max_missing_ratio``.
* **Never** normalise here — TimesFM 2.5 does it via ``normalize_inputs=True``.
* Reject series shorter than ``min_context``.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field

from prom_timesfm.collector import Series


class PreprocessConfig(BaseModel):
    """Knobs for the preprocessing stage."""

    step_seconds: int = Field(..., ge=1)
    ffill_max_steps: int = Field(default=5, ge=0)
    max_missing_ratio: float = Field(default=0.20, ge=0.0, le=1.0)
    min_context: int = Field(default=256, ge=1)


@dataclass
class PreprocessReport:
    """Per-batch summary, useful for logging and surfacing as metrics."""

    input_series: int = 0
    output_series: int = 0
    dropped_too_short: int = 0
    dropped_too_sparse: int = 0


class Preprocessor:
    """Resample + gap-fill + quality-filter a list of ``Series``."""

    def __init__(self, config: PreprocessConfig) -> None:
        self._cfg = config

    def process(self, series_list: list[Series]) -> tuple[list[Series], PreprocessReport]:
        report = PreprocessReport(input_series=len(series_list))
        out: list[Series] = []
        for s in series_list:
            cleaned = self._process_one(s, report)
            if cleaned is not None:
                out.append(cleaned)
        report.output_series = len(out)
        return out, report

    # ------------------------------------------------------------------

    def _process_one(self, s: Series, report: PreprocessReport) -> Series | None:
        if s.length == 0:
            report.dropped_too_short += 1
            return None

        # Build a pandas Series indexed by tz-naive UTC seconds, then resample.
        idx = pd.to_datetime(s.timestamps, unit="s", utc=True)
        ps = pd.Series(s.values.astype(np.float32), index=idx)
        # Replace +/- inf with NaN so they're treated as missing.
        ps = ps.replace([np.inf, -np.inf], np.nan)

        rule = f"{self._cfg.step_seconds}s"
        # `mean` collapses multiple raw points per bucket; missing buckets become NaN.
        resampled = ps.resample(rule).mean()

        # Forward-fill short gaps only.
        if self._cfg.ffill_max_steps > 0:
            resampled = resampled.ffill(limit=self._cfg.ffill_max_steps)

        if resampled.empty:
            report.dropped_too_short += 1
            return None

        n = len(resampled)
        missing = int(resampled.isna().sum())
        if n > 0 and missing / n > self._cfg.max_missing_ratio:
            report.dropped_too_sparse += 1
            return None

        if n < self._cfg.min_context:
            report.dropped_too_short += 1
            return None

        new_ts = (resampled.index.view("int64") // 1_000_000_000).astype(np.int64)
        new_vals = resampled.to_numpy(dtype=np.float32, copy=True)

        return Series(labels=s.labels, timestamps=new_ts, values=new_vals)
