# Runbook: ForecasterHighErrorRate

## Symptom

`rate(forecaster_inference_errors_total[10m]) > 0.1` for 10 minutes.

## Quick triage

```bash
# 1. Break errors down by kind (collector, preprocess, writer, unexpected)
curl -s localhost:8080/metrics | grep forecaster_inference_errors_total

# 2. Look at recent error logs
kubectl -n forecaster logs -l app.kubernetes.io/component=service --tail=300 \
  | jq 'select(.level == "error" or .level == "critical")'
```

## By error kind

### `kind="collector"`

The PromQL query failed. Most often:

- 4xx from Prometheus (bad query syntax) — `targets.yaml` may need a fix
- Auth: bearer token expired / Workload Identity misconfigured
- Mimir tenant header missing — set `prometheus.tenant.{header,id}`

### `kind="preprocess"`

All series for a target were rejected (too short / too sparse). Either:

- Target was newly added and metrics don't have enough history yet — wait
- A Prometheus scrape is failing upstream, so the series exists but is empty
- The metric was renamed / removed — update or remove the target

### `kind="writer"`

Pushgateway is rejecting the push. Check:

- Pushgateway pod is healthy
- Auth secret materialised by ExternalSecret
- Cardinality limits — if a target produces tens of thousands of series,
  the Pushgateway may OOM (move to remote_write instead)

### `kind="unexpected"`

A code path raised. File an issue with the trace_id from logs; the
service-side Tempo span has the full call tree.

## When to page

- > 1 errors/sec for 10m+ across multiple targets
- All targets failing simultaneously (treat as ForecasterStale)
