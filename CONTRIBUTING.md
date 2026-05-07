# Contributing

Thanks for considering a contribution. This file covers local dev setup, the
PR checklist, and the common task of adding a new forecast target.

## Dev setup

```bash
git clone https://github.com/gpadidala/prom-timesfm-forecaster.git
cd prom-timesfm-forecaster

# Install uv (https://docs.astral.sh/uv/)
curl -LsSf https://astral.sh/uv/install.sh | sh

# Sync deps (no torch — test suite mocks TimesFM)
uv sync

# Install pre-commit hooks
uv run pre-commit install

# Run the gates
uv run ruff check .
uv run ruff format --check .
uv run mypy src/
uv run pytest tests/unit -v
```

For the heavy ML deps (production-style):

```bash
uv sync --extra ml --extra profiling
```

## PR checklist

See [.github/pull_request_template.md](.github/pull_request_template.md).
Hard rules to watch for:

- No new hardcoded values — config flows through `pydantic-settings`
- Forecast metric names follow the §10 schema
- AKS uses AAD Workload Identity (never AAD Pod Identity)
- No secrets committed; use ExternalSecret references
- Coverage stays ≥ 80%
- `helm lint` passes for all three values files
- If touching `model.py`: TimesFM 2.5 API only

## Adding a new forecast target

A target is a row in `targets.yaml`:

```yaml
targets:
  - name: my_target            # → my_target_forecast{,_p10,_p50,_p90,_generated_*}
    promql: |
      sum by (service) (
        rate(http_requests_total{service="api"}[5m])
      )
    by: [service]
    context: 7d                 # 1 week of history
    step: 5m                    # 5-minute resolution
    horizon: 12                 # forecast 12*5m = 1 hour ahead
    quantiles: [0.1, 0.5, 0.9]  # default; override only if you need finer
```

Things that bite first-time target authors:

1. **Counters need `rate()`**: Bare `*_total` PromQL is rejected by config
   validation. The forecaster works on rates / gauges, not raw counters.
2. **Cardinality**: `samples_per_push = n_series × (horizon×4 + 1)`. A
   target with `by: [pod]` on a 10k-pod cluster + horizon 60 = 2.4M
   samples per push. Pushgateway will hate you. Either narrow the `by`
   clause or move to `remote_write` (see ADR-0002).
3. **Min context**: TimesFM needs ≥256 points for a meaningful forecast.
   `context_seconds / step_seconds` must clear that floor or the
   preprocessor will reject the series.
4. **Step alignment**: The collector aligns `end_time` down to a multiple
   of `step`. If your metric is scraped every 30s and you set `step: 60s`,
   you'll miss every other sample.

After adding a target, you'll typically also add a predictive alert in
`values.yaml`:

```yaml
observability:
  prometheusRule:
    predictive:
      - name: my_target
        actualQuery: sum(rate(http_requests_total{service="api"}[5m]))
        offsetSeconds: 300       # alert when actuals breach the band predicted 5m ago
        sloThreshold: 5000       # OR when p50 exceeds this at the offset
        severity: warning
```

## Adding a Grafana dashboard

Drop the JSON in `grafana/dashboards/`, increment the dashboard's `version`
field, and the file-provider in `grafana/provisioning/dashboards.yaml`
picks it up within 30 seconds.

## Releases

Releases are tag-driven:

```bash
git tag v0.2.0
git push origin v0.2.0
```

This triggers `release.yaml`:

1. `chart-releaser` packages the Helm chart and publishes to gh-pages
2. The image was already built+signed+SBOM'd on `main`; the tag retags it
3. A GitHub Release is cut with rendered manifests for AKS/GKE/EKS attached

Pre-release validation runs on every PR via `ci.yaml`, `helm-lint.yaml`,
`build-and-sign.yaml`, and `e2e-kind.yaml`.

## Code style

- `ruff` is the formatter and linter. Configuration in `ruff.toml`.
- `mypy --strict` on `src/prom_timesfm/`. Configuration in `mypy.ini`.
- Module imports at the top of files; lazy imports only when justified
  (TimesFM, torch — adding a `# noqa: PLC0415` is fine in those cases).
- Default to no comments; only write a comment when the *why* is non-obvious.

## Reporting bugs / requesting features

Use the templates under `.github/ISSUE_TEMPLATE/`. The feature template
includes a check that the request doesn't fall into the spec §20
out-of-scope set.
