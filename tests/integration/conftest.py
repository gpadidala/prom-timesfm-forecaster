"""Integration test conftest — brings up the docker-compose stack.

The stack lives at the repo root (`docker-compose.yaml`) and provides:

* Prometheus on :9090 (scraping the forecaster + the Pushgateway)
* Pushgateway on :9091
* Grafana on :3000 (dashboards provisioned)

Usage::

    uv run pytest -m integration

Set ``KEEP_STACK=1`` to leave containers running between runs. By default
they're brought up fresh and torn down at session end.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
COMPOSE_FILE = ROOT / "docker-compose.yaml"


def _docker_compose_available() -> bool:
    return shutil.which("docker") is not None and COMPOSE_FILE.exists()


@pytest.fixture(scope="session")
def compose_stack() -> Iterator[dict[str, str]]:
    """Bring the compose stack up for the session, yield endpoint URLs."""
    if not _docker_compose_available():
        pytest.skip("docker compose not available")

    keep = os.environ.get("KEEP_STACK") == "1"

    subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE_FILE), "up", "-d", "prometheus", "pushgateway"],
        cwd=ROOT,
        check=True,
    )

    endpoints = {
        "prometheus": "http://localhost:9090",
        "pushgateway": "http://localhost:9091",
    }

    # Poll until both are healthy (max 60s).
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        try:
            httpx.get(f"{endpoints['prometheus']}/-/ready", timeout=1.0).raise_for_status()
            httpx.get(f"{endpoints['pushgateway']}/-/ready", timeout=1.0).raise_for_status()
            break
        except Exception:
            time.sleep(1.0)
    else:
        pytest.fail("compose stack failed to become healthy within 60s")

    yield endpoints

    if not keep:
        subprocess.run(
            ["docker", "compose", "-f", str(COMPOSE_FILE), "down", "-v"],
            cwd=ROOT,
            check=False,
        )
