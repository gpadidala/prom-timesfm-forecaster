from __future__ import annotations

import numpy as np

from prom_timesfm.collector import Series
from prom_timesfm.preprocessor import PreprocessConfig, Preprocessor

from .conftest import make_series


def test_passes_through_clean_series() -> None:
    p = Preprocessor(PreprocessConfig(step_seconds=60, min_context=128))
    inp = [make_series(n_points=512, step_seconds=60, seed=1)]
    out, report = p.process(inp)
    assert report.input_series == 1
    assert report.output_series == 1
    assert report.dropped_too_short == 0
    assert report.dropped_too_sparse == 0
    assert out[0].length >= 128


def test_drops_too_short_series() -> None:
    p = Preprocessor(PreprocessConfig(step_seconds=60, min_context=128))
    inp = [make_series(n_points=64, step_seconds=60, seed=1)]
    out, report = p.process(inp)
    assert out == []
    assert report.dropped_too_short == 1


def test_drops_too_sparse_series() -> None:
    p = Preprocessor(
        PreprocessConfig(
            step_seconds=60, min_context=128, max_missing_ratio=0.10, ffill_max_steps=0
        )
    )
    s = make_series(n_points=512, step_seconds=60, seed=1)
    # Inject 50% NaN.
    vals = s.values.copy()
    vals[::2] = np.nan
    sparse = Series(labels=s.labels, timestamps=s.timestamps, values=vals)
    out, report = p.process([sparse])
    assert out == []
    assert report.dropped_too_sparse == 1


def test_ffill_recovers_short_gaps() -> None:
    p = Preprocessor(
        PreprocessConfig(
            step_seconds=60, min_context=128, max_missing_ratio=0.10, ffill_max_steps=5
        )
    )
    s = make_series(n_points=512, step_seconds=60, seed=1)
    vals = s.values.copy()
    # 1% NaN scattered — well within ffill capacity.
    rng = np.random.default_rng(0)
    idxs = rng.choice(len(vals), size=5, replace=False)
    vals[idxs] = np.nan
    sparse = Series(labels=s.labels, timestamps=s.timestamps, values=vals)
    out, report = p.process([sparse])
    assert report.output_series == 1
    assert not np.any(np.isnan(out[0].values))


def test_resample_to_coarser_step_collapses_points() -> None:
    p = Preprocessor(PreprocessConfig(step_seconds=120, min_context=128))
    inp = [make_series(n_points=512, step_seconds=60, seed=1)]
    out, report = p.process(inp)
    assert report.output_series == 1
    # 60s → 120s halves the count (approx; depends on edges).
    assert 250 <= out[0].length <= 260


def test_inf_values_treated_as_missing() -> None:
    p = Preprocessor(
        PreprocessConfig(
            step_seconds=60, min_context=128, max_missing_ratio=0.10, ffill_max_steps=5
        )
    )
    s = make_series(n_points=512, step_seconds=60, seed=1)
    vals = s.values.copy()
    vals[10] = np.inf
    vals[20] = -np.inf
    bad = Series(labels=s.labels, timestamps=s.timestamps, values=vals)
    out, report = p.process([bad])
    assert report.output_series == 1
    assert not np.any(np.isinf(out[0].values))


def test_empty_series_dropped() -> None:
    p = Preprocessor(PreprocessConfig(step_seconds=60, min_context=128))
    empty = Series(
        labels={"a": "b"},
        timestamps=np.array([], dtype=np.int64),
        values=np.array([], dtype=np.float32),
    )
    out, report = p.process([empty])
    assert out == []
    assert report.dropped_too_short == 1


def test_report_counts_mixed_inputs() -> None:
    p = Preprocessor(PreprocessConfig(step_seconds=60, min_context=128))
    good = make_series(n_points=512, seed=1)
    short = make_series(n_points=10, seed=2)
    _out, report = p.process([good, short])
    assert report.input_series == 2
    assert report.output_series == 1
    assert report.dropped_too_short == 1
