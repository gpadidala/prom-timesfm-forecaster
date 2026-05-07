# prom-timesfm-forecaster

Production-grade Kubernetes-native forecasting platform for predictive SRE.
Pulls metrics from Prometheus / Grafana Mimir, runs zero-shot probabilistic
forecasts with **Google TimesFM 2.5**, emits forecasts back as Prometheus
metrics, and powers Grafana dashboards + predictive alerts.

[![CI](https://github.com/gpadidala/prom-timesfm-forecaster/actions/workflows/ci.yaml/badge.svg)](https://github.com/gpadidala/prom-timesfm-forecaster/actions/workflows/ci.yaml)
[![Helm Lint](https://github.com/gpadidala/prom-timesfm-forecaster/actions/workflows/helm-lint.yaml/badge.svg)](https://github.com/gpadidala/prom-timesfm-forecaster/actions/workflows/helm-lint.yaml)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

## What it does

```
Prometheus / Mimir ──PromQL──> Forecaster ──TimesFM 2.5──> Pushgateway ──> Prometheus ──> Grafana
                                    │
                                    └──> Predictive alerts (band breach, predicted SLO breach)
```

For every metric you declare in `targets.yaml`, the forecaster produces five
new metric families with the next horizon's p10 / p50 / p90 envelope:

```
<metric>_forecast{forecast_offset_s="300", ...labels}                  → mean
<metric>_forecast_p10{forecast_offset_s="300", ...labels}              → p10
<metric>_forecast_p50{forecast_offset_s="300", ...labels}              → p50
<metric>_forecast_p90{forecast_offset_s="300", ...labels}              → p90
<metric>_forecast_generated_timestamp_seconds{...labels}                → freshness
```

Alert when an actual breaches the band, or when the band itself predicts an
SLO breach. See [ARCHITECTURE.md](ARCHITECTURE.md) for the full data flow.

## 90-second quickstart (AKS)

```bash
# 1. Add the chart repo (after the first release)
helm repo add prom-timesfm https://gpadidala.github.io/prom-timesfm-forecaster
helm repo update

# 2. Install with AKS profile (AAD Workload Identity)
helm install prom-timesfm prom-timesfm/prom-timesfm \
  --namespace forecaster --create-namespace \
  -f deploy/helm/prom-timesfm/values-aks.yaml \
  --set prometheus.url=http://mimir-query-frontend.mimir:8080/prometheus \
  --set pushgateway.url=pushgateway.observability:9091 \
  --set cloud.workloadIdentity.clientId=$AZURE_CLIENT_ID

# 3. Provision the dashboards
kubectl -n grafana create configmap prom-timesfm-dashboards \
  --from-file=grafana/dashboards/

# 4. (Optional) configure predictive alerts in your values:
#    observability.prometheusRule.predictive:
#      - name: api_qps
#        actualQuery: sum(rate(http_requests_total[5m]))
#        offsetSeconds: 300
#        sloThreshold: 5000
```

GKE and EKS have parallel `values-gke.yaml` and `values-eks.yaml` profiles
(Workload Identity Federation and IRSA respectively). See
[OPERATIONS.md](OPERATIONS.md).

## Why TimesFM 2.5

- **Zero-shot**: no fine-tuning per metric. Drop in, get forecasts.
- **Probabilistic**: full p10–p90 envelope, not just a point estimate.
- **Foundation model**: trained on hundreds of billions of timepoints —
  generalises better than per-metric ARIMA/Prophet for SRE shapes.

## Hard requirements

| | |
|---|---|
| Model | `google/timesfm-2.5-200m-pytorch` (zero-shot only) |
| Kubernetes | 1.28+ with Istio 1.22+, KEDA 2.14+ |
| Identity | AKS: AAD Workload Identity · GKE: WIF · EKS: IRSA |
| Python | 3.11+ (image: chainguard distroless) |
| Image | multi-arch amd64+arm64, cosign-signed, syft SBOM, Trivy-gated |

## Repository tour

```
src/prom_timesfm/        # core library + service + worker
deploy/helm/prom-timesfm/ # chart with AKS/GKE/EKS values
grafana/dashboards/      # 3 dashboards (internals, anomalies, capacity)
docs/runbooks/           # one per PrometheusRule alert
docs/adr/                # architectural decisions
.github/workflows/       # CI, build+sign, helm-lint, release, e2e-kind
examples/                # targets.yaml flavours, MCP descriptor
```

## Local development

```bash
uv sync                                    # install deps (no torch)
uv run pytest tests/unit -v                # 131 unit tests, ~5s
uv run pytest --cov=src/prom_timesfm       # coverage report
uv run ruff check .                        # lint
uv run mypy src/                           # types

uv run python -m prom_timesfm version      # CLI smoke
uv run python -m prom_timesfm worker --help

# Integration tests against a real compose stack
docker compose up -d prometheus pushgateway
uv run pytest -m integration
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for adding new targets / extending.

## SENTINEL integration

The service exposes an MCP-compatible tool descriptor at `/mcp/tools` so the
[SENTINEL](https://github.com/gpadidala/sentinel) AI-SRE platform can
auto-discover and call `forecast_metric` as part of its reasoning loop.
See spec §18 + [examples/mcp-tool-descriptor.json](examples/mcp-tool-descriptor.json).

## Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md) — design, data flow, capacity model
- [OPERATIONS.md](OPERATIONS.md) — install, upgrade, rollback, capacity table
- [CONTRIBUTING.md](CONTRIBUTING.md) — dev setup, adding targets, releases
- [docs/runbooks/](docs/runbooks/) — alert response playbooks
- [docs/adr/](docs/adr/) — architectural decisions (TimesFM 2.5, Pushgateway, AAD)
- [CLAUDE.md](CLAUDE.md) — conventions for Claude Code sessions

## License

Apache-2.0. See [LICENSE](LICENSE).
