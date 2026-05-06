# CLAUDE.md — prom-timesfm-forecaster

Conventions for Claude Code sessions on this repository.

## Project shape

- Python package: `src/prom_timesfm/` (PEP 621 layout, `uv` managed).
- Two entrypoints share one forecasting core:
  - Batch: `python -m prom_timesfm worker` (CronJob).
  - Service: `uvicorn prom_timesfm.service:app` (KEDA-scaled FastAPI).
- Deploy: single Helm chart at `deploy/helm/prom-timesfm/` with three values files
  (`values-aks.yaml`, `values-gke.yaml`, `values-eks.yaml`).

## Hard rules — do not violate

1. **TimesFM 2.5 only**: `google/timesfm-2.5-200m-pytorch`. The 2.5 API is breaking
   from 2.0 — see `src/prom_timesfm/model.py` for the canonical wrapper.
2. **Model weights are baked into the image at build time**. No runtime HF pulls.
3. **AKS auth = AAD Workload Identity** (`azure.workload.identity/use: "true"`).
   Never AAD Pod Identity.
4. **Forecast metric schema is contractual** (see `ARCHITECTURE.md` §10). Five families
   per target: `<name>_forecast`, `_p10`, `_p50`, `_p90`,
   `_forecast_generated_timestamp_seconds`. Do not improvise names.
5. **No hardcoded values** — config flows through `src/prom_timesfm/config.py`
   (pydantic-settings + YAML).
6. **No secrets in repo** — use External Secrets Operator references.

## Where new code goes

| Concern | Module |
|---|---|
| Config / settings | `src/prom_timesfm/config.py` |
| PromQL collection | `src/prom_timesfm/collector.py` |
| Resample / gap-fill | `src/prom_timesfm/preprocessor.py` |
| TimesFM wrapper | `src/prom_timesfm/model.py` |
| Pushgateway / remote_write | `src/prom_timesfm/writer.py` |
| FastAPI app | `src/prom_timesfm/service.py` |
| HTTP routes | `src/prom_timesfm/api/routes.py` |
| Pydantic schemas | `src/prom_timesfm/api/schemas.py` |
| CronJob entrypoint | `src/prom_timesfm/worker.py` |
| Self-observability | `src/prom_timesfm/{logging_setup,tracing,metrics}.py` |

## Testing

```bash
uv run pytest -v                          # unit + collected integration
uv run pytest tests/unit -v               # unit only (fast)
uv run pytest -m integration              # docker-compose stack required
uv run pytest --cov=src/prom_timesfm --cov-report=term-missing
```

- Unit tests **mock TimesFM** via `tests/unit/conftest.py` `FakeForecaster`.
- Coverage gate: ≥ 80% on `src/prom_timesfm/` (configured in `pyproject.toml`).

## Common gotchas

- TimesFM `quantile_forecast` indices: `0=mean, 1..9=p10..p90` (not zero-indexed
  percentiles). See `src/prom_timesfm/model.py::QUANTILE_INDICES`.
- Counter metrics must be wrapped in `rate()` *in the PromQL*, not in the
  preprocessor. Config validation rejects bare `*_total` queries.
- Pushgateway writes **replace** prior samples for the grouping key — pushing a
  shorter horizon than before silently drops old samples.

## Helm

Values contract is enforced by tests under `tests/helm/`. If you add a new knob,
add a `lookup` test or schema entry alongside it. Three values files must all
`helm lint` cleanly in CI.

## Lint / type / format

- Ruff is the formatter and linter (`ruff.toml`).
- Mypy is `--strict` on `src/prom_timesfm/` (`mypy.ini`).
- Pre-commit runs both plus gitleaks. Install: `pre-commit install`.
