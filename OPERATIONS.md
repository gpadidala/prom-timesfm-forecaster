# Operations

How to install, upgrade, and operate the prom-timesfm-forecaster on AKS,
GKE, and EKS.

## Prerequisites (all clouds)

- Kubernetes 1.28+
- Helm 3.14+
- Istio 1.22+ (sidecar mode) installed in the target namespace
- KEDA 2.14+ installed cluster-wide
- Prometheus Operator (or compatible) for `ServiceMonitor` + `PrometheusRule`
  CRDs
- A reachable Prometheus / Mimir read endpoint
- A reachable Pushgateway (or a Mimir distributor for remote_write —
  see ADR-0002)
- An OTLP collector if you want traces (Tempo recommended)
- A Pyroscope server if you want profiling

## AKS — install (recommended path)

### 1. Configure AAD Workload Identity (one-time per cluster)

```bash
# Create the federated identity
az identity create \
  --resource-group $RG --name prom-timesfm-mi
export AZURE_CLIENT_ID=$(az identity show -g $RG -n prom-timesfm-mi --query clientId -o tsv)

# Federate to the K8s service account (after `helm install`)
az identity federated-credential create \
  --name prom-timesfm-fed \
  --identity-name prom-timesfm-mi \
  --resource-group $RG \
  --issuer $(az aks show -g $RG -n $AKS --query oidcIssuerProfile.issuerUrl -o tsv) \
  --subject system:serviceaccount:forecaster:prom-timesfm
```

### 2. Install the chart

```bash
helm install prom-timesfm deploy/helm/prom-timesfm \
  --namespace forecaster --create-namespace \
  -f deploy/helm/prom-timesfm/values-aks.yaml \
  --set prometheus.url=http://mimir-query-frontend.mimir:8080/prometheus \
  --set pushgateway.url=pushgateway.observability:9091 \
  --set cloud.workloadIdentity.clientId=$AZURE_CLIENT_ID \
  --set keda.triggers[0].metadata.serverAddress=http://prometheus.monitoring:9090
```

### 3. Verify

```bash
kubectl -n forecaster get pod,cronjob,svc
kubectl -n forecaster logs -l app.kubernetes.io/component=service --tail=50 \
  | jq 'select(.event | startswith("model warm"))'

# After the first scheduled worker run (default: every 5 min)
kubectl -n observability port-forward svc/pushgateway 9091:9091 &
curl -s localhost:9091/metrics | grep _forecast | head
```

## GKE — install

```bash
# 1. Bind a Google Service Account to the Kubernetes Service Account
gcloud iam service-accounts create prom-timesfm
gcloud projects add-iam-policy-binding $PROJECT \
  --member "serviceAccount:prom-timesfm@$PROJECT.iam.gserviceaccount.com" \
  --role "roles/monitoring.viewer"
gcloud iam service-accounts add-iam-policy-binding \
  prom-timesfm@$PROJECT.iam.gserviceaccount.com \
  --role roles/iam.workloadIdentityUser \
  --member "serviceAccount:$PROJECT.svc.id.goog[forecaster/prom-timesfm]"

# 2. Install
helm install prom-timesfm deploy/helm/prom-timesfm \
  --namespace forecaster --create-namespace \
  -f deploy/helm/prom-timesfm/values-gke.yaml \
  --set prometheus.url=https://monitoring.googleapis.com/v1/projects/$PROJECT/location/global/prometheus \
  --set pushgateway.url=pushgateway.observability:9091 \
  --set 'cloud.workloadIdentity.serviceAccountAnnotations.iam\.gke\.io/gcp-service-account'=prom-timesfm@$PROJECT.iam.gserviceaccount.com
```

## EKS — install

```bash
# 1. Create an IAM role with AMP read permissions trusted by the OIDC provider
eksctl create iamserviceaccount \
  --cluster $EKS \
  --namespace forecaster \
  --name prom-timesfm \
  --attach-policy-arn arn:aws:iam::aws:policy/AmazonPrometheusQueryAccess \
  --override-existing-serviceaccounts \
  --approve

# 2. Install with serviceAccount.create=false so eksctl-created SA is reused
helm install prom-timesfm deploy/helm/prom-timesfm \
  --namespace forecaster \
  -f deploy/helm/prom-timesfm/values-eks.yaml \
  --set serviceAccount.create=false \
  --set serviceAccount.name=prom-timesfm \
  --set prometheus.url=https://aps-workspaces.$REGION.amazonaws.com/workspaces/$WORKSPACE_ID \
  --set pushgateway.url=pushgateway.observability:9091
```

## Upgrade

```bash
helm upgrade prom-timesfm deploy/helm/prom-timesfm \
  --namespace forecaster \
  -f deploy/helm/prom-timesfm/values-aks.yaml \
  --reuse-values \
  --set image.tag=$NEW_VERSION

# Watch the rollout
kubectl -n forecaster rollout status deploy/prom-timesfm-service
```

The CronJob is recreated atomically; in-flight Job pods complete on the old
image, the next schedule fires on the new image. Forecast metrics in the
Pushgateway are unaffected (they're keyed by job, not pod).

### Rollback

```bash
helm rollback prom-timesfm 0 -n forecaster   # 0 = previous revision
```

If a forecast schema change rolled out, you may need to also clear stale
samples from the Pushgateway:

```bash
curl -X DELETE http://pushgateway:9091/metrics/job/timesfm_<target>/forecaster/timesfm
```

## Capacity planning

| Targets × series × horizon | Worker mem | Service mem | Pushgateway mem |
|---|---|---|---|
| 5 × 100 × 60   | 4 GB  | 4 GB  | 50 MB |
| 10 × 1k × 60   | 8 GB  | 6 GB  | 250 MB |
| 20 × 10k × 60  | 16 GB | 12 GB | 5 GB *(consider remote_write)* |

Above 1 GB of Pushgateway memory, switch to writing directly into Mimir via
`remote_write` (see ADR-0002 for the migration steps).

## Backups & disaster recovery

The forecaster is **stateless** — model weights are baked into the image,
configuration is in the Helm values + a ConfigMap, forecasts live in
Prometheus/Pushgateway. There is nothing to back up at the forecaster
layer; standard Prometheus / Mimir backup procedures cover the data plane.

Re-installing the chart with the same values is a complete recovery.

## Secrets

The chart never owns secrets directly (HC-15). All auth materials are
referenced by `secretRef` and produced by an External Secrets Operator
`ExternalSecret` you wire from your SecretStore (AKV / GSM / SSM):

```yaml
prometheus:
  auth:
    type: bearer
    secretRef: prom-timesfm-prometheus-auth   # ExternalSecret target

pushgateway:
  auth:
    type: basic
    secretRef: prom-timesfm-pushgateway-auth
```

The Secret itself must hold env-var-shaped keys, e.g.
`PROM_TIMESFM_PROMETHEUS__AUTH__TOKEN=...` so the Deployment / CronJob
`envFrom` lifts them transparently.

## Troubleshooting

| Symptom | First place to look |
|---|---|
| No forecasts in Pushgateway | [forecast-stale runbook](docs/runbooks/forecast-stale.md) |
| Inference error rate spike | [high-mape runbook](docs/runbooks/high-mape.md) |
| Pod approaching memory limit | [pod-oom runbook](docs/runbooks/pod-oom.md) |
| Service not ready (`/readyz` 503) | model warmup failing; check pod logs for `model warm-up failed` |
| Worker exits non-zero | `kubectl -n forecaster logs job/<job-name>`; per-target diagnostics in `target=` field |
| KEDA never scales the service | confirm `keda.triggers[0].metadata.serverAddress` reaches the Prometheus that scrapes the forecaster |

## Removing the chart

```bash
helm uninstall prom-timesfm -n forecaster
kubectl delete namespace forecaster
# Optional: clean up forecast metrics from Pushgateway
curl -X DELETE http://pushgateway:9091/metrics/job/timesfm
```
