"""Top-level pytest configuration shared across unit, integration, and e2e tests."""

from __future__ import annotations

import sys
from pathlib import Path

# Ensure src/ layout is importable when tests are invoked outside `uv run`.
ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
