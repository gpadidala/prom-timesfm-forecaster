"""Time-grid helpers: alignment, ranges, and human-readable duration parsing.

All timestamps are integer Unix seconds (UTC). Forecast horizons and PromQL
query windows are integer multiples of a fixed `step` cadence — never floats.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

import numpy as np

_DURATION_RE = re.compile(r"^\s*(\d+)\s*([smhdw])\s*$")
_DURATION_UNITS: dict[str, int] = {
    "s": 1,
    "m": 60,
    "h": 60 * 60,
    "d": 60 * 60 * 24,
    "w": 60 * 60 * 24 * 7,
}


def parse_duration(spec: str | int) -> int:
    """Parse a Prometheus-style duration into integer seconds.

    Accepts ``"30s"``, ``"5m"``, ``"1h"``, ``"7d"``, ``"2w"``. Bare integers
    pass through (assumed to be seconds).

    Raises ``ValueError`` on unknown formats — the SRE will need to fix
    targets.yaml, not silently get wrong horizons.
    """
    if isinstance(spec, int):
        if spec < 0:
            raise ValueError(f"duration must be non-negative, got {spec}")
        return spec
    match = _DURATION_RE.match(spec)
    if match is None:
        raise ValueError(f"invalid duration {spec!r}; expected e.g. '30s', '5m', '1h'")
    value, unit = match.groups()
    return int(value) * _DURATION_UNITS[unit]


def align_down(timestamp: int, step_seconds: int) -> int:
    """Floor ``timestamp`` to the nearest multiple of ``step_seconds``."""
    if step_seconds <= 0:
        raise ValueError(f"step_seconds must be positive, got {step_seconds}")
    return (timestamp // step_seconds) * step_seconds


def make_grid(start: int, end: int, step_seconds: int) -> np.ndarray:
    """Return the integer Unix-second grid ``[start, start+step, ..., end]``.

    Both endpoints are inclusive; ``end`` must lie exactly on the grid.
    Returned dtype is ``int64`` to match collector outputs.
    """
    if step_seconds <= 0:
        raise ValueError(f"step_seconds must be positive, got {step_seconds}")
    if end < start:
        raise ValueError(f"end ({end}) precedes start ({start})")
    if (end - start) % step_seconds != 0:
        raise ValueError(
            f"end-start ({end - start}) is not a multiple of step ({step_seconds})"
        )
    return np.arange(start, end + 1, step_seconds, dtype=np.int64)


def now_utc_seconds() -> int:
    """Return current UTC time as integer Unix seconds."""
    return int(datetime.now(tz=UTC).timestamp())
