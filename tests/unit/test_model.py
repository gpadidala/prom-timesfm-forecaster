"""Model wrapper tests.

These tests stay away from the real ``timesfm`` import — that pulls torch and
takes minutes on a cold machine. Instead we either:

* Test the data-only surface (ForecastResult, QUANTILE_INDICES).
* Inject fake ``timesfm`` and ``torch`` modules into ``sys.modules`` to
  exercise ``_ensure_loaded`` / ``forecast`` plumbing.
"""

from __future__ import annotations

import sys
import types
from datetime import UTC, datetime

import numpy as np
import pytest

from prom_timesfm.collector import Series
from prom_timesfm.config import ModelConfig
from prom_timesfm.model import (
    QUANTILE_INDICES,
    ForecastResult,
    TimesFMForecaster,
)

from .conftest import make_series


class TestQuantileIndices:
    def test_known_keys(self) -> None:
        assert QUANTILE_INDICES["mean"] == 0
        assert QUANTILE_INDICES["p10"] == 1
        assert QUANTILE_INDICES["p50"] == 5
        assert QUANTILE_INDICES["p90"] == 9

    def test_all_ten_indices(self) -> None:
        assert sorted(QUANTILE_INDICES.values()) == list(range(10))


class TestForecastResult:
    def _result(self) -> ForecastResult:
        n, h = 2, 5
        point = np.ones((n, h), dtype=np.float32)
        quantiles = np.zeros((n, h, 10), dtype=np.float32)
        for i in range(10):
            quantiles[:, :, i] = float(i)
        return ForecastResult(
            point=point,
            quantiles=quantiles,
            series_labels=[{"x": "a"}, {"x": "b"}],
            horizon=h,
            step_seconds=60,
            generated_at=datetime(2026, 1, 1, tzinfo=UTC),
        )

    def test_n_series(self) -> None:
        assert self._result().n_series == 2

    def test_quantile_lookup(self) -> None:
        r = self._result()
        np.testing.assert_array_equal(r.quantile("mean"), np.zeros((2, 5)))
        np.testing.assert_array_equal(r.quantile("p10"), np.ones((2, 5)))
        np.testing.assert_array_equal(r.quantile("p90"), 9 * np.ones((2, 5)))

    def test_unknown_quantile_raises(self) -> None:
        with pytest.raises(KeyError):
            self._result().quantile("p99")


# --- TimesFMForecaster with injected fake modules --------------------------


class _FakeTorchCuda:
    @staticmethod
    def is_available() -> bool:
        return False


class _FakeTorch:
    cuda = _FakeTorchCuda()

    @staticmethod
    def set_float32_matmul_precision(_p: str) -> None:
        pass


class _FakeForecastConfig:
    def __init__(self, **kwargs: object) -> None:
        self.kwargs = kwargs


class _FakeTimesFMModel:
    def __init__(self) -> None:
        self.compiled_with: object | None = None
        self.forecast_calls: list[tuple[int, int]] = []

    def compile(self, cfg: _FakeForecastConfig) -> None:
        self.compiled_with = cfg

    def forecast(
        self, *, horizon: int, inputs: list[np.ndarray]
    ) -> tuple[np.ndarray, np.ndarray]:
        self.forecast_calls.append((horizon, len(inputs)))
        n = len(inputs)
        last = np.array([float(arr[-1]) for arr in inputs], dtype=np.float32)
        point = np.broadcast_to(last[:, None], (n, horizon)).copy()
        quant = np.zeros((n, horizon, 10), dtype=np.float32)
        return point, quant


class _FakeTimesFMClass:
    @staticmethod
    def from_pretrained(_ckpt: str) -> _FakeTimesFMModel:
        return _FakeTimesFMModel()


class _FakeTimesFMModule:
    TimesFM_2p5_200M_torch = _FakeTimesFMClass
    ForecastConfig = _FakeForecastConfig


@pytest.fixture
def patched_modules(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_torch = types.ModuleType("torch")
    fake_torch.set_float32_matmul_precision = _FakeTorch.set_float32_matmul_precision  # type: ignore[attr-defined]
    fake_torch.cuda = _FakeTorch.cuda  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setitem(sys.modules, "timesfm", _FakeTimesFMModule())  # type: ignore[arg-type]


def test_warm_loads_and_runs_dummy(patched_modules: None) -> None:
    f = TimesFMForecaster(ModelConfig(max_context=128, max_horizon=16))
    f.warm()
    assert f._model is not None  # type: ignore[unreachable]
    assert f.device == "cpu"
    assert f.load_seconds >= 0.0


def test_forecast_with_fake_module(patched_modules: None) -> None:
    f = TimesFMForecaster(ModelConfig(max_context=512, max_horizon=32))
    series = [make_series(n_points=256, seed=i) for i in range(2)]
    out = f.forecast(series, horizon=10)
    assert out.point.shape == (2, 10)
    assert out.quantiles.shape == (2, 10, 10)
    assert out.horizon == 10
    assert out.step_seconds == 60
    assert len(out.series_labels) == 2


def test_forecast_truncates_to_max_context(patched_modules: None) -> None:
    f = TimesFMForecaster(ModelConfig(max_context=128, max_horizon=16))
    series = [make_series(n_points=512, seed=1)]
    out = f.forecast(series, horizon=8)
    assert out.point.shape == (1, 8)


def test_forecast_rejects_empty_input(patched_modules: None) -> None:
    f = TimesFMForecaster(ModelConfig())
    with pytest.raises(ValueError, match="empty"):
        f.forecast([], horizon=10)


def test_forecast_rejects_horizon_out_of_range(patched_modules: None) -> None:
    f = TimesFMForecaster(ModelConfig(max_horizon=16))
    series = [make_series(n_points=256, seed=1)]
    with pytest.raises(ValueError, match="horizon"):
        f.forecast(series, horizon=0)
    with pytest.raises(ValueError, match="horizon"):
        f.forecast(series, horizon=17)


def test_forecast_rejects_empty_series_input(patched_modules: None) -> None:
    f = TimesFMForecaster(ModelConfig())
    empty = Series(
        labels={"a": "b"},
        timestamps=np.array([], dtype=np.int64),
        values=np.array([], dtype=np.float32),
    )
    with pytest.raises(ValueError, match="empty"):
        f.forecast([empty], horizon=5)


def test_device_selection_cpu_explicit(patched_modules: None) -> None:
    f = TimesFMForecaster(ModelConfig(device="cpu"))
    f.warm()
    assert f.device == "cpu"


def test_device_selection_cuda_explicit(patched_modules: None) -> None:
    f = TimesFMForecaster(ModelConfig(device="cuda"))
    f.warm()
    assert f.device == "cuda"
