# Architecture

## Goals

1. Forecast SRE metrics with a **probabilistic envelope** (not just a point).
2. Return forecasts as **Prometheus metrics** — the same data plane operators
   already trust — rather than a bespoke API.
3. **Zero-shot**: no per-metric training.
4. Run cleanly on AKS / GKE / EKS with the same Helm chart and three values
   files.
5. Be **observable like a tier-1 service** (RED + USE + traces + logs +
   profiles), because we eat our own dogfood.

## Data flow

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
                                            │ ForecastResult (point + 10 quantiles)
                                            ▼
                                   ┌──────────────────┐
   ┌──────────────┐ <─push──       │ PushgatewayWriter│
   │  Pushgateway │◄───────────────│   (5 families)   │
   └──────┬───────┘                └──────────────────┘
          │ scraped
          ▼
   ┌──────────────┐
   │  Prometheus  │ ──> Grafana, alertmanager, SENTINEL
   └──────────────┘
```

The pipeline is invoked from two entrypoints — same code, different shape:

- **Batch** (CronJob): `python -m prom_timesfm worker` runs every 5 minutes,
  iterates `targets.yaml`, exits with the count of failed targets.
- **Service** (FastAPI + KEDA): on-demand `/v1/forecast` and
  `/v1/forecast/batch` for ad-hoc queries from Grafana datasources, the
  SENTINEL agent, or chat-ops bots.

## Why two execution paths?

Batch is the right shape for declared, scheduled forecasts: the model loads
once, processes every target, exits. CronJob+BackoffLimit handles retries.
Forecasts arrive in Prometheus on a predictable cadence — alerting is
straightforward.

The service path is for **interactive** queries where someone wants a fresh
forecast right now (debugging an anomaly, exploring capacity headroom). KEDA
scales it from 1 → N replicas based on RPS so cold pods stay cheap. Both
paths share `BatchWorker._run_one`-equivalent logic via the same core
modules — there is exactly one forecasting pipeline, exposed twice.

## Forecast metric schema (the contract)

For each target named `<name>`, we emit 5 gauge families per push (spec §10):

| Metric | Cardinality per push |
|---|---|
| `<name>_forecast` | n_series × horizon |
| `<name>_forecast_p10` | n_series × horizon |
| `<name>_forecast_p50` | n_series × horizon |
| `<name>_forecast_p90` | n_series × horizon |
| `<name>_forecast_generated_timestamp_seconds` | n_series |

The grouping key is `{job="timesfm_<name>", forecaster="timesfm"}` —
each push *replaces* prior samples for the group, so cardinality is a
function of n_series × horizon, not of time.

### Cardinality math

For a single target with N series and H-step horizon:

    samples_per_push = N × (H × 4 + 1)        # 4 gauges per offset + 1 generated_at
    bytes_per_sample ≈ 100 (Pushgateway, ~uncompressed)
    pushgateway_memory ≈ N × H × 400 bytes

Worked example: 1000 series × 60-step horizon ≈ 24 MB per target. Ten such
targets ≈ 240 MB resident in Pushgateway. Plan accordingly: above ~1 GB,
move to remote_write directly into Mimir.

## Self-observability

The forecaster monitors itself with the same stack it serves (HC-10):

- **Metrics** (`/metrics`, `forecaster_*` namespace) — RED on HTTP +
  inference, USE on collector + writer, freshness gauge per target.
- **Logs** — structlog → JSON on stderr, Loki-friendly. Every record carries
  trace_id / span_id from the active OTel span.
- **Traces** — OTLP → Tempo, span tree per forecast:
  `forecast_target → collect → preprocess → inference → write`.
- **Profiles** — pyroscope-io agent at 100Hz when enabled.

The `forecaster-internals` Grafana dashboard (Phase 9) is the home base for
all of the above.

## Key design decisions

See [docs/adr/](docs/adr/) for the full record. The big ones:

- **TimesFM 2.5 only** — no other model, no per-metric fine-tuning. Reasons
  in [ADR-0001](docs/adr/0001-timesfm-2.5-only.md).
- **Pushgateway, not direct remote_write** — why and when to switch in
  [ADR-0002](docs/adr/0002-pushgateway-vs-remotewrite.md).
- **AAD Workload Identity for AKS** — never AAD Pod Identity (deprecated).
  Rationale and migration in [ADR-0003](docs/adr/0003-aks-workload-identity.md).

## Capacity model

| Workload | CPU req / lim | Mem req / lim | Notes |
|---|---|---|---|
| Worker (10 targets, 1k series, h=60) | 2 / 4 | 8 / 16 GB | TimesFM weights ~1 GB resident |
| Service (steady, 5 RPS) | 1 / 2 | 6 / 12 GB | KEDA scales replicas on RPS |
| Service (burst, 50 RPS) | 1 / 2 | 8 / 16 GB | Per-replica; KEDA fans out |

Memory dominates over CPU for TimesFM 2.5 — the weights are the floor and
the per-call input tensor is the ceiling. See
[docs/runbooks/pod-oom.md](docs/runbooks/pod-oom.md) for the full math.

## Failure modes & mitigations

| Failure | Detection | Mitigation |
|---|---|---|
| Model fails to load | `/readyz` 503; `forecaster_model_load_seconds=0` | Pod restart; check baked weights at `/opt/model` |
| Single target collector failure | `forecaster_inference_errors_total{kind="collector"}` | Per-target isolation; siblings continue |
| Pushgateway unreachable | `forecaster_pushgateway_pushes_total{status="error"}` | Retry next CronJob run; alert on `ForecasterStale` |
| Out of memory | `ForecasterPodOOMRisk` | Coarsen step or cap series; see runbook |
| Forecast diverges from actual | `MetricAnomaly_<target>` | Real anomaly OR regime shift; runbook walks both |

## What's intentionally out of scope

Per spec §20:

- Custom training / fine-tuning of TimesFM (zero-shot only)
- Multi-variate covariate forecasts (XReg) — stub interface only
- Bespoke web UI — Grafana is the UI
- End-user authentication — service is internal, behind Istio mTLS + AuthorizationPolicy
- Anomaly *root-causing* — that's SENTINEL's job; this platform only flags
