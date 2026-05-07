"""CLI entrypoint: ``python -m prom_timesfm <command>``.

Commands:

* ``worker``  — one-shot batch run over targets.yaml (used by Kubernetes CronJob).
* ``serve``   — start the FastAPI service via uvicorn.
* ``version`` — print the package version.

Exit code: ``worker`` returns the number of failed targets (capped at 64) so
the CronJob ``BackoffLimit`` and Prometheus alert on
``forecaster_target_last_success_timestamp_seconds`` can both react.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys

from prom_timesfm import __version__
from prom_timesfm.config import load_settings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="prom-timesfm", description=__doc__)
    parser.add_argument("--config", help="Path to config YAML (overrides PROM_TIMESFM_CONFIG)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_worker = sub.add_parser("worker", help="run one batch pass over targets.yaml")
    p_worker.add_argument(
        "--targets",
        help="Override targets file path (default: from settings.targets_file)",
    )
    p_worker.add_argument(
        "--only",
        nargs="+",
        help="Only run the named targets (subset filter)",
    )

    p_serve = sub.add_parser("serve", help="start the FastAPI inference service")
    p_serve.add_argument("--host", default="0.0.0.0")  # noqa: S104 — service listens on all interfaces
    p_serve.add_argument("--port", type=int, default=8080)

    sub.add_parser("version", help="print package version")

    args = parser.parse_args(argv)

    if args.cmd == "version":
        print(__version__)
        return 0

    yaml_path = args.config or os.environ.get("PROM_TIMESFM_CONFIG")
    settings = load_settings(yaml_path) if yaml_path else load_settings()
    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    if args.cmd == "worker":
        from prom_timesfm.config import filter_targets, load_targets  # noqa: PLC0415
        from prom_timesfm.worker import BatchWorker  # noqa: PLC0415

        targets_path = args.targets or settings.targets_file
        targets = load_targets(targets_path)
        if args.only:
            targets = filter_targets(targets, args.only)
        if not targets:
            logging.warning("no targets to process")
            return 0
        report = BatchWorker(settings).run(targets)
        logging.info(
            "worker complete: ok=%d failed=%d total=%d elapsed=%.2fs",
            report.targets_ok,
            report.targets_failed,
            report.targets_total,
            report.elapsed_seconds,
        )
        return min(report.targets_failed, 64)

    if args.cmd == "serve":
        import uvicorn  # noqa: PLC0415

        uvicorn.run(
            "prom_timesfm.service:app",
            host=args.host,
            port=args.port,
            log_level=settings.log_level.lower(),
        )
        return 0

    return 1  # pragma: no cover - argparse rejects unknown commands


if __name__ == "__main__":
    sys.exit(main())
