# prom-timesfm-forecaster

Production-grade Kubernetes-native forecasting platform that pulls SRE metrics from
Prometheus / Grafana Mimir, runs zero-shot probabilistic forecasts using
**Google TimesFM 2.5**, and emits forecasts back as Prometheus metrics for use in
Grafana dashboards and predictive alerts.

> **Status:** Phase 0 bootstrap. See [build phases](#build-phases) below.

## Why

Traditional alerting fires *after* a problem occurs. This platform forecasts the next
1h–24h of every metric you care about, exposes the p10/p50/p90 envelope as Prometheus
gauges, and lets you alert when:

- the actual breaches the forecast envelope (anomaly on band)
- the forecast itself predicts an SLO/capacity breach (predictive alerting)

It is the foundation of the SENTINEL AI-SRE platform's predictive layer.

## 90-second quickstart (AKS)

```bash
# 1. Add the Helm repo (after first release)
helm repo add prom-timesfm https://gpadidala.github.io/prom-timesfm-forecaster
helm repo update

# 2. Install with AKS values
helm install prom-timesfm prom-timesfm/prom-timesfm \
  --namespace forecaster --create-namespace \
  -f deploy/helm/prom-timesfm/values-aks.yaml \
  --set prometheus.url=http://mimir-query-frontend.mimir:8080/prometheus \
  --set pushgateway.url=pushgateway.observability:9091 \
  --set cloud.workloadIdentity.clientId=$AZURE_CLIENT_ID

# 3. Provision the Grafana dashboards
kubectl -n grafana create configmap prom-timesfm-dashboards \
  --from-file=grafana/dashboards/
```

See [OPERATIONS.md](OPERATIONS.md) for GKE / EKS, capacity planning, and upgrades.

## Architecture

```
Prometheus/Mimir ──PromQL──> Forecaster ──TimesFM 2.5──> Pushgateway ──> Prometheus ──> Grafana
                                                                            └──> Predictive alerts
```

Two execution paths share the same forecasting core:

- **Batch worker** (Kubernetes `CronJob`): scheduled forecasts of declared targets
- **Inference service** (`FastAPI`, KEDA-scaled): on-demand forecasts via HTTP/MCP

Full details in [ARCHITECTURE.md](ARCHITECTURE.md).

## Hard requirements

| | |
|---|---|
| Model | `google/timesfm-2.5-200m-pytorch` (zero-shot, no fine-tuning) |
| Kubernetes | 1.28+ with Istio 1.22+, KEDA 2.14+ |
| Identity | AKS: AAD Workload Identity · GKE: Workload Identity Federation · EKS: IRSA |
| Python | 3.11+ |

## Build phases

| Phase | Status | Description |
|---|---|---|
| 0  | done | Bootstrap (uv, lint/type/test config, pre-commit) |
| 1  | todo | Core forecasting library |
| 2  | todo | FastAPI inference service |
| 3  | todo | Batch worker (CronJob) |
| 4  | todo | Container build (multi-arch, baked weights, cosign-signed) |
| 5  | todo | Helm chart (AKS profile) |
| 6  | todo | Helm values for GKE + EKS |
| 7  | todo | CI/CD (GitHub Actions) |
| 8  | todo | Self-observability |
| 9  | todo | Grafana dashboards |
| 10 | todo | Prometheus alerting rules |
| 11 | todo | Integration + e2e tests |
| 12 | todo | Full documentation |

## Local development

```bash
uv sync --all-extras
uv run pytest -v
uv run ruff check .
uv run mypy src/
```

## License

Apache-2.0. See [LICENSE](LICENSE).
