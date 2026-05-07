# prom-timesfm-forecaster

Production-grade Kubernetes-native forecasting platform for predictive SRE.
Pulls metrics from Prometheus / Grafana Mimir, runs **zero-shot probabilistic
forecasts** with **Google TimesFM 2.5**, emits forecasts back as Prometheus
metrics, and powers Grafana dashboards + predictive alerts.

[![CI](https://github.com/gpadidala/prom-timesfm-forecaster/actions/workflows/ci.yaml/badge.svg)](https://github.com/gpadidala/prom-timesfm-forecaster/actions/workflows/ci.yaml)
[![Helm Lint](https://github.com/gpadidala/prom-timesfm-forecaster/actions/workflows/helm-lint.yaml/badge.svg)](https://github.com/gpadidala/prom-timesfm-forecaster/actions/workflows/helm-lint.yaml)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

---

## Table of contents

- [What it does](#what-it-does)
- [Why this exists](#why-this-exists)
- [Architecture at a glance](#architecture-at-a-glance)
- [The forecast metric contract](#the-forecast-metric-contract)
- [Prerequisites](#prerequisites)
- [Quickstart (any cloud, ~5 minutes)](#quickstart-any-cloud--5-minutes)
- [Full install — AKS](#full-install--aks)
- [Full install — GKE](#full-install--gke)
- [Full install — EKS](#full-install--eks)
- [Declaring forecast targets](#declaring-forecast-targets)
- [Configuring predictive alerts](#configuring-predictive-alerts)
- [Grafana dashboards](#grafana-dashboards)
- [Local development](#local-development)
- [Building the container image](#building-the-container-image)
- [CI/CD pipelines](#cicd-pipelines)
- [Troubleshooting](#troubleshooting)
- [Configuration reference](#configuration-reference)
- [SENTINEL / MCP integration](#sentinel--mcp-integration)
- [Security model](#security-model)
- [FAQ](#faq)
- [Repository layout](#repository-layout)
- [License](#license)

---

## What it does

For every metric you declare in `targets.yaml`, the forecaster produces five
new Prometheus metric families with the next-horizon p10 / p50 / p90 envelope:

```
<metric>_forecast{forecast_offset_s="300", ...labels}                  → mean
<metric>_forecast_p10{forecast_offset_s="300", ...labels}              → p10
<metric>_forecast_p50{forecast_offset_s="300", ...labels}              → p50
<metric>_forecast_p90{forecast_offset_s="300", ...labels}              → p90
<metric>_forecast_generated_timestamp_seconds{...labels}                → freshness
```

You then alert when an actual breaches the band, or when the band itself
predicts an SLO breach. Examples live in
[examples/targets.aks.yaml](examples/targets.aks.yaml) and
[examples/targets.gke.yaml](examples/targets.gke.yaml).

## Why this exists

Traditional alerting is reactive — it fires *after* a problem occurs.
Per-metric ARIMA / Prophet / Holt-Winters works for a handful of headline
metrics but doesn't scale to the hundreds an SRE platform actually has.

TimesFM 2.5 is a foundation model trained on hundreds of billions of
timepoints. It generalises across SRE-shaped signals (counters, rates,
seasonal usage, latency tails) **without per-metric training**. Drop in a
PromQL expression, get a probabilistic forecast in seconds.

## Architecture at a glance

```
                         ┌──────────────────────────────┐
                         │         targets.yaml         │
                         │  (declarative, GitOps-owned) │
                         └──────────────┬───────────────┘
                                        │
                                        ▼
   ┌──────────────┐      PromQL    ┌──────────────────┐
   │ Prometheus / │◄───────────────│   PromCollector  │
   │    Mimir     │                │  (httpx, retry)  │
   └──────────────┘                └────────┬─────────┘
                                            │ list[Series]
                                            ▼
                                   ┌──────────────────┐
                                   │   Preprocessor   │
                                   │ resample, ffill, │
                                   │  drop sparse     │
                                   └────────┬─────────┘
                                            │ list[Series] (cleaned)
                                            ▼
                                   ┌──────────────────┐
                                   │ TimesFM 2.5 200M │
                                   │   PyTorch CPU/GPU│
                                   └────────┬─────────┘
                                            │ ForecastResult
                                            ▼
                                   ┌──────────────────┐
   ┌──────────────┐ <── push ──    │ PushgatewayWriter│
   │  Pushgateway │◄───────────────│   (5 families)   │
   └──────┬───────┘                └──────────────────┘
          │ scraped
          ▼
   ┌──────────────┐
   │  Prometheus  │ ──> Grafana, Alertmanager, SENTINEL
   └──────────────┘
```

Two execution paths share the same forecasting core:

- **Batch worker** (Kubernetes `CronJob`, default every 5 min): iterates
  every target in `targets.yaml`, exits with the count of failed targets so
  the CronJob backoff and the `ForecasterStale` alert can both react.
- **Inference service** (FastAPI + KEDA): on-demand `/v1/forecast` and
  `/v1/forecast/batch` for ad-hoc queries from Grafana datasources, the
  SENTINEL agent, or chat-ops bots.

Deeper rationale in [ARCHITECTURE.md](ARCHITECTURE.md).

## The forecast metric contract

This schema is **stable** — Grafana dashboards, Alertmanager rules, and the
SENTINEL MCP descriptor all read from it. Changing it requires an ADR + a
version bump.

| Metric | Type | Labels | Meaning |
|---|---|---|---|
| `<name>_forecast` | Gauge | `forecast_offset_s`, `<series labels>` | Point (mean) forecast |
| `<name>_forecast_p10` | Gauge | same | 10th percentile |
| `<name>_forecast_p50` | Gauge | same | Median |
| `<name>_forecast_p90` | Gauge | same | 90th percentile |
| `<name>_forecast_generated_timestamp_seconds` | Gauge | `<series labels>` | Unix time the forecast was produced |

`forecast_offset_s` is the integer seconds-ahead the gauge represents (e.g.
`300` for 5 minutes ahead). One forecast run emits one gauge sample per
`(series, offset)` pair.

Pushgateway grouping key: `{job="timesfm_<name>", forecaster="timesfm"}`.
Each push **replaces** prior samples for the group.

## Prerequisites

Whatever cloud you run on:

- Kubernetes **1.28+**
- Helm **3.14+**
- Istio **1.22+** (sidecar mode) installed in the namespace where the
  forecaster will run
- KEDA **2.14+** installed cluster-wide
- Prometheus Operator (or CRDs-compatible) for `ServiceMonitor` +
  `PrometheusRule`
- A reachable **Prometheus / Mimir** read endpoint
- A reachable **Pushgateway** (or a Mimir distributor for `remote_write` —
  see [ADR-0002](docs/adr/0002-pushgateway-vs-remotewrite.md))

Optional but recommended:

- **Grafana 11+** with the [provided datasource](examples/grafana-datasource.yaml)
- **Tempo** for traces (OTLP/gRPC, default endpoint
  `tempo.observability:4317`)
- **Loki** for logs (the forecaster emits structured JSON on stderr)
- **Pyroscope** for profiles
- **External Secrets Operator** for credential rotation (the chart never
  owns secrets directly)

Cloud-specific:

| Cloud | Required identity feature |
|---|---|
| **AKS** | OIDC issuer + AAD Workload Identity enabled on the cluster |
| **GKE** | Workload Identity Federation enabled on the cluster |
| **EKS** | OIDC provider configured for IRSA |

Concrete enablement commands are in the per-cloud sections below.

## Quickstart (any cloud, ~5 minutes)

The fastest path uses values for your cloud and lets you point at any
already-running Prometheus + Pushgateway:

```bash
# 1. Clone
git clone https://github.com/gpadidala/prom-timesfm-forecaster.git
cd prom-timesfm-forecaster

# 2. Create the namespace
kubectl create namespace forecaster

# 3. Install (substitute your URLs and cloud)
helm install prom-timesfm deploy/helm/prom-timesfm \
  --namespace forecaster \
  -f deploy/helm/prom-timesfm/values-aks.yaml \                  # or values-gke.yaml / values-eks.yaml
  --set prometheus.url=http://your-prometheus:9090 \
  --set pushgateway.url=your-pushgateway:9091 \
  --set cloud.workloadIdentity.clientId=$AZURE_CLIENT_ID         # AKS only

# 4. Wait for the service to be ready (model warm-up takes 20–60s on CPU)
kubectl -n forecaster rollout status deploy/prom-timesfm-service --timeout=180s

# 5. Verify
kubectl -n forecaster port-forward svc/prom-timesfm 8080:8080 &
curl -s http://localhost:8080/healthz
# {"status":"ok","model_loaded":true,"model_load_seconds":35.2}
```

The first scheduled worker run lands within 5 minutes (default cron). Until
then, no forecast metrics will appear in Prometheus — that's expected.

For the production-grade install with Workload Identity / IRSA, jump to
your cloud's section below.

---

## Full install — AKS

**Auth:** AAD Workload Identity (HC-3 — never AAD Pod Identity).

### 1. Enable AKS OIDC and Workload Identity (one-time, per cluster)

```bash
az aks update \
  --resource-group $RG \
  --name $AKS \
  --enable-oidc-issuer \
  --enable-workload-identity
```

### 2. Create the managed identity and federate it to the K8s SA

```bash
# Create the user-assigned managed identity
az identity create --resource-group $RG --name prom-timesfm-mi
export AZURE_CLIENT_ID=$(az identity show -g $RG -n prom-timesfm-mi --query clientId -o tsv)

# Get the cluster's OIDC issuer URL
export OIDC_ISSUER=$(az aks show -g $RG -n $AKS --query oidcIssuerProfile.issuerUrl -o tsv)

# Federate to the K8s ServiceAccount that the chart will create
az identity federated-credential create \
  --name prom-timesfm-fed \
  --identity-name prom-timesfm-mi \
  --resource-group $RG \
  --issuer $OIDC_ISSUER \
  --subject system:serviceaccount:forecaster:prom-timesfm \
  --audience api://AzureADTokenExchange
```

### 3. Grant the identity Mimir / Prometheus query permissions

The exact role binding depends on your Mimir deployment. For Azure Monitor
managed Prometheus, grant `Monitoring Reader` on the workspace. For a
self-hosted Mimir behind a frontend that trusts AAD tokens, configure that
trust separately.

### 4. Install the chart

```bash
helm install prom-timesfm deploy/helm/prom-timesfm \
  --namespace forecaster --create-namespace \
  -f deploy/helm/prom-timesfm/values-aks.yaml \
  --set prometheus.url=http://mimir-query-frontend.mimir:8080/prometheus \
  --set pushgateway.url=pushgateway.observability:9091 \
  --set cloud.workloadIdentity.clientId=$AZURE_CLIENT_ID \
  --set keda.triggers[0].metadata.serverAddress=http://prometheus.monitoring:9090
```

### 5. Verify end-to-end

```bash
# Service health
kubectl -n forecaster get pod,cronjob,svc

# Inference service warm-up
kubectl -n forecaster logs -l app.kubernetes.io/component=service --tail=50 | jq

# After the first CronJob run (default: every 5 min), check for forecast metrics
kubectl -n observability port-forward svc/pushgateway 9091:9091 &
curl -s http://localhost:9091/metrics | grep -E '_forecast(_|$)' | head -20
```

You should see five families per declared target.

---

## Full install — GKE

**Auth:** Workload Identity Federation.

### 1. Enable Workload Identity on the cluster (one-time)

```bash
gcloud container clusters update $GKE \
  --region $REGION \
  --workload-pool=$PROJECT.svc.id.goog
```

### 2. Create a Google Service Account and bind it to the K8s SA

```bash
# Create the GSA
gcloud iam service-accounts create prom-timesfm \
  --project=$PROJECT \
  --display-name="prom-timesfm-forecaster"

# Grant it Cloud Monitoring read permissions
gcloud projects add-iam-policy-binding $PROJECT \
  --member="serviceAccount:prom-timesfm@$PROJECT.iam.gserviceaccount.com" \
  --role="roles/monitoring.viewer"

# Bind the GSA to the K8s SA the chart will create
gcloud iam service-accounts add-iam-policy-binding \
  prom-timesfm@$PROJECT.iam.gserviceaccount.com \
  --role roles/iam.workloadIdentityUser \
  --member "serviceAccount:$PROJECT.svc.id.goog[forecaster/prom-timesfm]"
```

### 3. Install the chart

```bash
helm install prom-timesfm deploy/helm/prom-timesfm \
  --namespace forecaster --create-namespace \
  -f deploy/helm/prom-timesfm/values-gke.yaml \
  --set prometheus.url=https://monitoring.googleapis.com/v1/projects/$PROJECT/location/global/prometheus \
  --set pushgateway.url=pushgateway.observability:9091 \
  --set 'cloud.workloadIdentity.serviceAccountAnnotations.iam\.gke\.io/gcp-service-account'=prom-timesfm@$PROJECT.iam.gserviceaccount.com
```

### 4. Verify

Same as AKS step 5.

---

## Full install — EKS

**Auth:** IRSA (IAM Roles for Service Accounts).

### 1. Ensure the OIDC provider is associated (one-time)

```bash
eksctl utils associate-iam-oidc-provider --cluster $EKS --approve
```

### 2. Create the IAM role + bind to the K8s SA

```bash
eksctl create iamserviceaccount \
  --cluster $EKS \
  --namespace forecaster \
  --name prom-timesfm \
  --attach-policy-arn arn:aws:iam::aws:policy/AmazonPrometheusQueryAccess \
  --override-existing-serviceaccounts \
  --approve
```

This creates both the K8s SA `prom-timesfm` (with the
`eks.amazonaws.com/role-arn` annotation) and the IAM role with AMP read
permissions.

### 3. Install the chart (reusing the eksctl-created SA)

```bash
helm install prom-timesfm deploy/helm/prom-timesfm \
  --namespace forecaster \
  -f deploy/helm/prom-timesfm/values-eks.yaml \
  --set serviceAccount.create=false \
  --set serviceAccount.name=prom-timesfm \
  --set prometheus.url=https://aps-workspaces.$REGION.amazonaws.com/workspaces/$WORKSPACE_ID \
  --set pushgateway.url=pushgateway.observability:9091
```

### 4. Verify

Same as AKS step 5.

---

## Declaring forecast targets

Targets live in `targets.yaml`. The chart bundles them into a ConfigMap
mounted at `/app/targets.yaml`, or you can reference an external ConfigMap
with `--set targets.configMap=<name>` (handy if a separate GitOps repo owns
the targets).

### Minimal target

```yaml
targets:
  - name: api_qps                              # → metric prefix; must match [a-zA-Z_][a-zA-Z0-9_]*
    promql: rate(http_requests_total[5m])      # MUST wrap counters in rate() / irate() / increase()
    by: [service]
    context: 1d                                 # how much history to feed (human duration OR int seconds)
    step: 60s                                   # resampling cadence
    horizon: 60                                 # forecast horizon, in step counts (60 × 60s = 1h)
```

### Full-knob target

```yaml
targets:
  - name: cluster_memory_pressure
    promql: |
      avg by (cluster, region) (
        1 - (node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)
      )
    by: [cluster, region]
    context: 7d                                 # weekly seasonality
    step: 5m
    horizon: 24                                 # 2 hours ahead
    quantiles: [0.1, 0.5, 0.9]                  # default; override only if you need finer
```

### Three rules that catch first-time authors

1. **Counters need `rate()`**. Bare `*_total` queries are rejected by config
   validation. The forecaster works on rates / gauges, not raw counters.
2. **`min_context` is real**. The preprocessor drops series shorter than
   256 points. `context_seconds / step_seconds` must comfortably clear that
   floor or the target will silently produce no forecasts (and only show up
   via the `ForecasterStale` alert).
3. **Cardinality math**:
   `samples_per_push = n_series × (horizon × 4 + 1)`. A target with
   `by: [pod]` on a 10k-pod cluster + horizon 60 = 2.4M samples per push.
   Pushgateway will OOM. Either narrow the `by` clause, raise the `step`,
   or migrate to `remote_write`.

### Filtering at runtime

Run only specific targets ad-hoc:

```bash
python -m prom_timesfm worker --only api_qps cluster_memory_pressure
```

---

## Configuring predictive alerts

The chart's `PrometheusRule` automatically generates **3 always-on health
alerts** (`ForecasterStale`, `ForecasterHighErrorRate`, `ForecasterPodOOMRisk`)
plus **per-target predictive alerts** when you wire them in values:

```yaml
observability:
  prometheusRule:
    enabled: true
    predictive:
      - name: api_qps                                        # must match a target.name
        actualQuery: sum(rate(http_requests_total[5m]))      # how to read the live actual
        offsetSeconds: 300                                   # alert horizon (must match a forecast_offset_s sample)
        sloThreshold: 5000                                   # PredictedSLOBreach fires when p50 > this
        severity: warning                                    # default warning; set "critical" for tier-0
```

Each entry generates two alerts:

- `MetricAnomaly_<name>` — fires when actual is outside the **p10–p90**
  envelope predicted `offsetSeconds` ago. Indicates a regime shift or an
  unfolding incident.
- `PredictedSLOBreach_<name>` — fires when the **p50 forecast** at
  `offsetSeconds` exceeds `sloThreshold`. Capacity / mitigation should be
  prepared *before* the breach materialises.

Validate with promtool after any change:

```bash
helm template t deploy/helm/prom-timesfm \
  -f deploy/helm/prom-timesfm/values-aks.yaml \
  --set prometheus.url=http://t:9090 --set pushgateway.url=t:9091 \
  --set cloud.workloadIdentity.clientId=00000000-0000-0000-0000-000000000000 \
  --show-only templates/prometheusrule.yaml \
  | yq '.spec' | promtool check rules /dev/stdin
```

Alert response runbooks live in [docs/runbooks/](docs/runbooks/).

---

## Grafana dashboards

Three dashboards ship in [grafana/dashboards/](grafana/dashboards/):

| Dashboard | UID | Use it for |
|---|---|---|
| **Forecaster — Internals (RED + USE)** | `forecaster-internals` | The forecaster's own health: HTTP RPS / latency, inference duration, error rate by kind, stale targets, model load time |
| **Forecast — Anomalies** | `forecast-anomalies` | Per-target view: actual vs p10/p50/p90 envelope, anomaly status, freshness |
| **Forecast — Capacity Planning** | `capacity-forecast` | Predictive capacity: actual + multi-offset forecast trajectory, predicted-SLO-breach indicator |

### Provisioning (Grafana 11+)

```bash
# ConfigMap-mounted route (cluster Grafana)
kubectl -n grafana create configmap prom-timesfm-dashboards \
  --from-file=grafana/dashboards/

# Then in your Grafana Helm values:
# dashboardProviders:
#   dashboardproviders.yaml:
#     apiVersion: 1
#     providers:
#       - name: prom-timesfm
#         folder: Forecasting
#         type: file
#         options:
#           path: /var/lib/grafana/dashboards
# dashboardsConfigMaps:
#   - configMapName: prom-timesfm-dashboards
#     fileName: forecaster-internals.json
#   ...
```

Or import via the Grafana UI: **Dashboards → Import → Upload JSON file**.

The Forecast — Anomalies and Capacity Planning dashboards are **templated**
by `${target}`, `${horizon_s}`, and `${actual_query}` — one dashboard
serves every declared target by selecting the variables.

---

## Local development

```bash
# Install uv (https://docs.astral.sh/uv/) — one-time
curl -LsSf https://astral.sh/uv/install.sh | sh

# Sync deps (no torch — test suite mocks TimesFM)
uv sync

# Run all gates
uv run ruff check .
uv run ruff format --check .
uv run mypy src/
uv run pytest tests/unit -v

# Coverage report
uv run pytest tests/unit --cov=src/prom_timesfm --cov-report=term-missing

# CLI smoke
uv run python -m prom_timesfm version
uv run python -m prom_timesfm --help
uv run python -m prom_timesfm worker --help

# Install pre-commit hooks (ruff + mypy + gitleaks)
uv run pre-commit install
```

For the heavy ML deps (real TimesFM, real torch — production-style):

```bash
uv sync --extra ml --extra profiling
```

### Running the docker-compose stack

```bash
docker compose up -d prometheus pushgateway grafana
# Optionally also build + run the forecaster container:
docker compose up -d forecaster

# Run the integration tests against it
uv run pytest -m integration
```

Open Grafana at http://localhost:3000 (admin/admin), Prometheus at
http://localhost:9090, Pushgateway at http://localhost:9091.

To keep the stack between test runs:

```bash
KEEP_STACK=1 uv run pytest -m integration
```

---

## Building the container image

The Dockerfile is multi-stage; final runtime is **Chainguard distroless**
Python with **TimesFM 2.5 weights baked in** (HC-7 — zero runtime HuggingFace
pulls).

### PR-style build (no model bake; ~2 min)

```bash
docker buildx build \
  --platform linux/amd64,linux/arm64 \
  --build-arg BAKE_MODEL=false \
  --tag prom-timesfm:dev .
```

### Production build (with model bake; ~15 min, ~3.5 GB image)

```bash
docker buildx build \
  --platform linux/amd64,linux/arm64 \
  --build-arg BAKE_MODEL=true \
  --build-arg APP_VERSION=$(git describe --tags --always) \
  --tag ghcr.io/gpadidala/prom-timesfm:$(git describe --tags --always) \
  --push .
```

### With an HF token (gated repos)

```bash
echo "$HF_TOKEN" | docker buildx build \
  --secret id=hf_token,src=- \
  --build-arg BAKE_MODEL=true \
  -t prom-timesfm:weights .
```

CI (`build-and-sign.yaml`) does both architectures, signs with cosign
keyless OIDC, generates an SPDX SBOM via syft, and gates on Trivy
HIGH/CRITICAL findings.

---

## CI/CD pipelines

Five GitHub Actions workflows live in [.github/workflows/](.github/workflows/):

| Workflow | When | What |
|---|---|---|
| `ci` | every PR + push to main | ruff + ruff format + mypy `--strict` + pytest with coverage gate ≥ 80% |
| `build-and-sign` | every PR (no push) + push to main + tag | Multi-arch buildx → push to GHCR → cosign keyless sign → syft SPDX SBOM → Trivy HIGH/CRITICAL gate |
| `helm-lint` | PR/push touching `deploy/helm/**` | `helm lint` for AKS/GKE/EKS values + `helm template` render check + chart-testing |
| `e2e-kind` | PR/push touching `src/**`, `deploy/helm/**`, `Dockerfile` | kind cluster, install chart, smoke-test `/healthz` |
| `release` | tags `v*.*.*` | Sync chart version, chart-releaser packages + publishes to `gh-pages`, GitHub Release with rendered manifests |

### Cutting a release

```bash
git tag v0.1.0
git push origin v0.1.0
```

This triggers `release.yaml`, which:

1. Bumps Chart.yaml `version` and `appVersion` to match the tag
2. Runs `chart-releaser` to package the chart and publish to `gh-pages`
3. Creates a GitHub Release with rendered manifests for AKS/GKE/EKS attached

After the first tag, **enable GitHub Pages** in the repo settings →
Pages → Source: `gh-pages` branch. The Helm repo URL is then:

```bash
helm repo add prom-timesfm https://gpadidala.github.io/prom-timesfm-forecaster
helm repo update
helm install prom-timesfm prom-timesfm/prom-timesfm ...
```

---

## Troubleshooting

### "no forecasts in Pushgateway"

→ See [docs/runbooks/forecast-stale.md](docs/runbooks/forecast-stale.md).
Quick triage:

```bash
# Is the worker CronJob running?
kubectl -n forecaster get cronjob,job

# When was the last successful push?
kubectl -n forecaster port-forward svc/prom-timesfm 8080:8080 &
curl -s localhost:8080/metrics | grep _last_success
```

### Service not ready (`/readyz` returns 503)

Model warm-up is failing. Check pod logs:

```bash
kubectl -n forecaster logs -l app.kubernetes.io/component=service --tail=100 | jq
```

Look for `model warm-up failed`. Common causes:
- Image was built with `BAKE_MODEL=false` (no weights at `/opt/model`)
- HuggingFace download was rate-limited (use `--secret hf_token` next build)
- Pod memory limit too low (TimesFM weights need ~1 GB resident)

### High error rate

→ See [docs/runbooks/high-mape.md](docs/runbooks/high-mape.md).
Break errors down by kind:

```bash
curl -s localhost:8080/metrics | grep forecaster_inference_errors_total
# Possible kinds: collector, preprocess, writer, no_series, unexpected
```

### Pod approaching OOM

→ See [docs/runbooks/pod-oom.md](docs/runbooks/pod-oom.md).
Memory dominates over CPU; the cheapest mitigation is coarsening `step` in
`targets.yaml`.

### KEDA never scales the service

Confirm `keda.triggers[0].metadata.serverAddress` reaches the Prometheus
that scrapes the forecaster:

```bash
kubectl -n forecaster get scaledobject -o yaml
kubectl -n keda logs -l app=keda-operator --tail=100 | grep prom-timesfm
```

### Forecast looks "wrong"

Order of likelihood:
1. Too little context — bump `context` to a week if metric has weekly seasonality
2. Counter not wrapped in `rate()` — manifests as flat-line forecasts
3. Regime shift after a recent deploy — forecast re-converges over 1–2 cycles
4. Multi-modal distribution — split the target by mode (e.g. business-hours / off-hours)

### "no series matched the query" (HTTP 404)

The PromQL evaluated empty. Triage:
1. Run the query in the Prometheus UI **with the same `step`** the forecaster uses
2. Check the time window: forecaster queries `[end-context, end]`
3. Auth issues surface as `CollectorError` (502), not "no series" (404) — so
   if you see 404, auth is fine

---

## Configuration reference

Full `values.yaml` lives at
[deploy/helm/prom-timesfm/values.yaml](deploy/helm/prom-timesfm/values.yaml).
The most useful knobs:

| Path | Default | Notes |
|---|---|---|
| `image.repository` | `ghcr.io/gpadidala/prom-timesfm` | |
| `image.tag` | `""` (chart appVersion) | |
| `cloud.provider` | `aks` | `aks` / `gke` / `eks` |
| `cloud.workloadIdentity.enabled` | `true` | Set to `false` only for kind/local |
| `cloud.workloadIdentity.clientId` | `""` | AKS only — AZURE_CLIENT_ID |
| `cloud.workloadIdentity.serviceAccountAnnotations` | `{}` | GKE/EKS — set the SA annotation |
| `prometheus.url` | (required) | e.g. `http://mimir:8080/prometheus` |
| `prometheus.auth.type` | `none` | `none` / `bearer` / `basic` / `workload-identity` |
| `prometheus.auth.secretRef` | `""` | ExternalSecret target name |
| `prometheus.tenant.header` / `tenant.id` | `""` | Mimir / Cortex multi-tenancy (`X-Scope-OrgID`) |
| `pushgateway.url` | (required) | host:port (no scheme) |
| `pushgateway.jobPrefix` | `timesfm` | Becomes `<prefix>_<target>` in the grouping key |
| `worker.enabled` | `true` | Disable to run service-only |
| `worker.schedule` | `*/5 * * * *` | CronJob schedule |
| `worker.gpu.enabled` | `false` | + `runtimeClassName: nvidia` for GPU acceleration |
| `worker.resources.limits.memory` | `16Gi` | Bump if `pod-oom` runbook fires |
| `service.enabled` | `true` | Disable for batch-only deployments |
| `service.replicas` | `2` | Ignored when `keda.enabled=true` |
| `keda.enabled` | `true` | HPA is forbidden by HC-9; KEDA only |
| `keda.maxReplicas` | `10` | |
| `keda.triggers[0].metadata.serverAddress` | `""` | Prometheus URL for the KEDA scaler |
| `istio.enabled` | `true` | mTLS STRICT + L7 AuthorizationPolicy |
| `istio.authorizationPolicy.allowedNamespaces` | `[sentinel, grafana]` | Who can call /v1/* and /mcp/* |
| `networkPolicy.enabled` | `true` | Defence-in-depth alongside Istio |
| `targets.configMap` | `""` | If set, chart uses external CM; otherwise inline |
| `targets.data.targets` | `[]` | Inline target list |
| `observability.serviceMonitor.enabled` | `true` | Prometheus Operator scrape config |
| `observability.prometheusRule.enabled` | `true` | 3 health alerts always; predictive list opt-in |
| `observability.prometheusRule.predictive` | `[]` | See [Configuring predictive alerts](#configuring-predictive-alerts) |
| `observability.tracing.enabled` | `true` | OTLP/gRPC to Tempo |
| `observability.tracing.otlpEndpoint` | `tempo.observability:4317` | |
| `observability.tracing.sampleRatio` | `0.1` | Fraction of traces sampled |
| `observability.pyroscope.enabled` | `true` | Profiling agent at 100Hz |
| `logging.level` | `INFO` | `DEBUG` / `INFO` / `WARNING` / `ERROR` |

### Environment variable equivalents

The CronJob and service both read settings from environment variables with
prefix `PROM_TIMESFM_` and `__` as the nested separator:

| Setting | Env var |
|---|---|
| `prometheus.url` | `PROM_TIMESFM_PROMETHEUS__URL` |
| `prometheus.auth.token` | `PROM_TIMESFM_PROMETHEUS__AUTH__TOKEN` |
| `pushgateway.url` | `PROM_TIMESFM_PUSHGATEWAY__URL` |
| `model.checkpoint` | `PROM_TIMESFM_MODEL__CHECKPOINT` |
| `tracing.enabled` | `PROM_TIMESFM_TRACING__ENABLED` |
| `log_level` | `PROM_TIMESFM_LOG_LEVEL` |

Pull from `Secret` via `envFrom` — see
[deploy/helm/prom-timesfm/templates/cronjob-worker.yaml](deploy/helm/prom-timesfm/templates/cronjob-worker.yaml).

---

## SENTINEL / MCP integration

The service exposes an MCP-compatible tool descriptor at `/mcp/tools` so the
[SENTINEL](https://github.com/gpadidala/sentinel) AI-SRE platform can
auto-discover and call `forecast_metric` as part of its reasoning loop.

### Usage from the SENTINEL config

```yaml
mcp_servers:
  - name: prom-timesfm
    descriptor_url: http://prom-timesfm.forecaster:8080/mcp/tools
```

The full descriptor is in
[examples/mcp-tool-descriptor.json](examples/mcp-tool-descriptor.json).
Schemas (input + output) are embedded so SENTINEL renders the tool
without out-of-band documentation.

### Direct call

```bash
curl -X POST http://prom-timesfm.forecaster:8080/v1/forecast \
  -H 'Content-Type: application/json' \
  -d '{
    "promql": "rate(http_requests_total{service=\"api\"}[5m])",
    "context_seconds": 86400,
    "step_seconds": 60,
    "horizon_steps": 60
  }' | jq
```

---

## Security model

| Layer | Control |
|---|---|
| **Identity** | AKS: AAD Workload Identity · GKE: WIF · EKS: IRSA. Never AAD Pod Identity (HC-3). |
| **Pod-to-pod** | Istio sidecar mTLS STRICT (`PeerAuthentication`). |
| **L7 RBAC** | Istio `AuthorizationPolicy` — `/healthz`, `/readyz`, `/metrics` open within the mesh; `/v1/*` and `/mcp/*` restricted to declared caller namespaces. |
| **Network** | `NetworkPolicy` defence-in-depth alongside Istio. |
| **Pod security** | `runAsNonRoot: true`, `readOnlyRootFilesystem: true`, capabilities dropped, `seccompProfile: RuntimeDefault`. |
| **Secrets** | Chart never owns Secrets directly (HC-15). All auth materials referenced via External Secrets Operator. |
| **Image supply chain** | cosign keyless OIDC sign · syft SPDX SBOM · Trivy HIGH/CRITICAL gate · multi-arch (amd64/arm64) · chainguard distroless base. |

A `security-review` skill ships with the Claude Code workflow — run before
shipping any non-trivial change.

---

## FAQ

**Q: Why TimesFM 2.5 specifically?**
The 2.5 release added the continuous quantile head we depend on for the
p10/p50/p90 envelope. 2.0 quantiles were less reliable for SRE shapes.
See [ADR-0001](docs/adr/0001-timesfm-2.5-only.md).

**Q: Can I use a different forecasting model?**
Not without an ADR-0001 successor. The schema is wired across dashboards
and alerts; swapping models would either break those or replicate the
exact 10-quantile output structure (which is unique to TimesFM 2.5).

**Q: Why Pushgateway instead of remote_write?**
The Pushgateway grouping-key model maps cleanly to "replace all samples for
this `(target, forecaster)` group" — exactly the semantics we need. For
high-cardinality deployments, `remote_write` is the documented escape
hatch. See [ADR-0002](docs/adr/0002-pushgateway-vs-remotewrite.md).

**Q: Does it work without Istio?**
Yes — set `istio.enabled=false`. You lose mTLS and the L7 AuthorizationPolicy;
fall back to a `NetworkPolicy` for ingress restrictions. Not recommended in
production multi-tenant clusters.

**Q: GPU support?**
Yes — set `worker.gpu.enabled=true` and `worker.gpu.runtimeClassName=nvidia`.
TimesFM 2.5 inference is ~5× faster on a T4 vs CPU. The same image runs on
both.

**Q: What's the first-call latency?**
Cold model load: 20–60s on CPU, 5–15s on GPU. Subsequent forecasts:
~50ms per series at horizon 60.

**Q: Can the forecast metric schema change?**
The schema is contractual. A change requires an ADR + a major version bump
+ Grafana dashboard updates + alert updates + SENTINEL tool descriptor
update. Don't take it lightly.

**Q: How do I run only on a few clusters / regions?**
The `worker.nodeSelector` + `worker.tolerations` knobs target the worker;
the service uses `service.nodeSelector` + `service.tolerations`. For
Karpenter / Cluster Autoscaler, the spot-tolerant defaults in
`values-aks.yaml` are a reasonable starting point.

---

## Repository layout

```
prom-timesfm-forecaster/
├── README.md                      # this file
├── ARCHITECTURE.md                # design rationale, data flow, capacity model
├── OPERATIONS.md                  # install, upgrade, capacity, secrets
├── CONTRIBUTING.md                # dev setup, PR checklist, adding targets
├── CLAUDE.md                      # conventions for Claude Code sessions
├── LICENSE                        # Apache-2.0
├── Dockerfile                     # multi-stage, chainguard distroless, baked weights
├── docker-compose.yaml            # local stack (Prometheus + Pushgateway + Grafana + forecaster)
├── pyproject.toml                 # uv-managed Python project
├── targets.yaml                   # default forecast targets
├── src/prom_timesfm/              # core library + service + worker
│   ├── config.py                  # pydantic-settings + YAML loader
│   ├── collector.py               # PromQL collector (httpx, retry, auth-pluggable)
│   ├── preprocessor.py            # resample, ffill, drop sparse
│   ├── model.py                   # TimesFM 2.5 wrapper (lazy import)
│   ├── writer.py                  # Pushgateway writer (5-family schema)
│   ├── service.py                 # FastAPI app factory
│   ├── worker.py                  # CronJob entrypoint
│   ├── api/                       # routes + schemas
│   ├── util/                      # timegrid, labels
│   ├── metrics.py                 # forecaster_* RED+USE metrics
│   ├── logging_setup.py           # structlog → JSON
│   └── tracing.py                 # OTLP → Tempo
├── tests/
│   ├── unit/                      # 131 tests, mock TimesFM via FakeForecaster
│   ├── integration/               # docker-compose stack required (-m integration)
│   └── load/                      # k6 load script
├── deploy/helm/prom-timesfm/      # Helm chart
│   ├── Chart.yaml
│   ├── values.yaml                # contract
│   ├── values-aks.yaml            # AAD Workload Identity profile
│   ├── values-gke.yaml            # WIF profile
│   ├── values-eks.yaml            # IRSA profile
│   └── templates/                 # 14 manifests
├── grafana/
│   ├── dashboards/                # 3 dashboards (internals, anomalies, capacity)
│   └── provisioning/              # dashboards.yaml provider config
├── docs/
│   ├── runbooks/                  # one per PrometheusRule alert
│   └── adr/                       # 3 ADRs (TimesFM 2.5, Pushgateway, AAD WI)
├── examples/
│   ├── targets.aks.yaml           # Azure-flavoured targets
│   ├── targets.gke.yaml           # GKE/GMP-flavoured targets
│   ├── mcp-tool-descriptor.json   # SENTINEL MCP descriptor
│   ├── grafana-datasource.yaml    # Grafana datasource provisioning
│   └── slack-webhook.example.json # Alertmanager Slack receiver
├── .github/
│   ├── workflows/                 # ci, build-and-sign, helm-lint, e2e-kind, release
│   ├── CODEOWNERS
│   ├── pull_request_template.md
│   └── ISSUE_TEMPLATE/
└── .claude/
    └── skills/                    # timesfm-forecasting, prometheus-querying
```

---

## License

[Apache-2.0](LICENSE).

---

*Built end-to-end with [Claude Code](https://claude.com/code) + Claude
Opus 4.7.*
