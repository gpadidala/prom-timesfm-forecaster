from __future__ import annotations

import numpy as np
import pytest

from prom_timesfm.util.timegrid import (
    align_down,
    make_grid,
    now_utc_seconds,
    parse_duration,
)


class TestParseDuration:
    @pytest.mark.parametrize(
        ("spec", "expected"),
        [
            ("30s", 30),
            ("5m", 300),
            ("1h", 3600),
            ("2h", 7200),
            ("1d", 86_400),
            ("1w", 604_800),
            ("  30s  ", 30),
            (42, 42),
            (0, 0),
        ],
    )
    def test_parses_valid_durations(self, spec: str | int, expected: int) -> None:
        assert parse_duration(spec) == expected

    @pytest.mark.parametrize("spec", ["", "foo", "30y", "5", "1.5h", "h", "-30s"])
    def test_rejects_invalid_spec(self, spec: str) -> None:
        with pytest.raises(ValueError):
            parse_duration(spec)

    def test_rejects_negative_int(self) -> None:
        with pytest.raises(ValueError):
            parse_duration(-1)


class TestAlignDown:
    def test_already_aligned(self) -> None:
        assert align_down(60, 60) == 60

    def test_floors_to_step(self) -> None:
        assert align_down(125, 60) == 120

    def test_zero_step_rejected(self) -> None:
        with pytest.raises(ValueError):
            align_down(60, 0)


class TestMakeGrid:
    def test_basic_grid(self) -> None:
        grid = make_grid(0, 300, 60)
        assert grid.dtype == np.int64
        assert grid.tolist() == [0, 60, 120, 180, 240, 300]

    def test_single_point(self) -> None:
        assert make_grid(100, 100, 60).tolist() == [100]

    def test_misaligned_endpoints_rejected(self) -> None:
        with pytest.raises(ValueError):
            make_grid(0, 250, 60)

    def test_end_before_start_rejected(self) -> None:
        with pytest.raises(ValueError):
            make_grid(300, 0, 60)

    def test_zero_step_rejected(self) -> None:
        with pytest.raises(ValueError):
            make_grid(0, 60, 0)


def test_now_utc_seconds_is_int() -> None:
    v = now_utc_seconds()
    assert isinstance(v, int)
    assert v > 1_700_000_000  # later than 2023-11-14
