# Runbook: ForecasterStale / MetricAnomaly / PredictedSLOBreach

## Symptom

One of:

- **ForecasterStale** — `time() - forecaster_target_last_success_timestamp_seconds > 900`
- **MetricAnomaly_<target>** — actual outside the predicted p10–p90 envelope for 10m
- **PredictedSLOBreach_<target>** — TimesFM p50 forecast at horizon exceeds the SLO

All three share the same investigation flow: the forecasting pipeline is either
stuck, the upstream metric distribution has shifted, or capacity is genuinely
about to break.

## Quick triage (≤ 2 min)

```bash
# 1. Is the worker CronJob running?
kubectl -n forecaster get cronjob,job
kubectl -n forecaster logs -l app.kubernetes.io/component=worker --tail=200

# 2. When was the last successful push for the affected target?
kubectl -n forecaster port-forward svc/prom-timesfm 8080:8080
curl -s localhost:8080/metrics | grep -E "forecaster_target_last_success.*<target>"

# 3. Is the inference service healthy?
curl -s localhost:8080/healthz
curl -s localhost:8080/readyz
```

## ForecasterStale — likely causes

| Symptom | Likely cause | Action |
|---|---|---|
| Worker pod fails on startup | image pull / weight load | check pod events; weights baked at build time should be present at `/opt/model` |
| Worker runs but exits non-zero | per-target failure (collector / preprocessor) | inspect worker logs for the affected `target=` |
| Worker never scheduled | CronJob disabled / suspended | `kubectl -n forecaster patch cronjob prom-timesfm-worker -p '{"spec":{"suspend":false}}'` |
| `_pushgateway_pushes_total{status="error"}` rising | Pushgateway unreachable / auth | verify `pushgateway.url`, External Secret materialised |

## MetricAnomaly — likely causes

The actual metric is genuinely outside what TimesFM predicted. Either an
incident is unfolding, or a regime shift (deploy, traffic ramp, schedule
change) has invalidated the recent forecast distribution.

1. Cross-reference with deploy / change events for the target system.
2. If a regime shift, the forecast will re-converge over the next hour. The
   alert is still useful — it surfaced the change.
3. If a real incident, escalate to the owning team. The forecast band tells
   you the magnitude of the deviation.

## PredictedSLOBreach — likely causes

TimesFM forecasts a breach `offsetSeconds` ahead. You have time to act.

1. Confirm the forecast trend on the **Forecast — Capacity Planning** dashboard.
2. Decide between scaling now, throttling at the edge, or letting the breach
   land (sometimes the right answer for non-prod environments).
3. If the prediction is wrong (forecast keeps overshooting actual), tune the
   `sloThreshold` upward or move the target's `step` / `horizon` so the
   forecast covers a more representative window.

## Escalation

Page `@sre-on-call` if:

- ForecasterStale persists past 30 minutes (whole pipeline is down)
- MetricAnomaly fires for ≥ 3 distinct targets simultaneously (likely
  upstream Prometheus / Mimir incident)
- PredictedSLOBreach is for a Tier-0 service and the predicted breach is
  within 1 hour
