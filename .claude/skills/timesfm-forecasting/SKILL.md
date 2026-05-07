---
name: timesfm-forecasting
description: Conventions for declaring, tuning, and interpreting TimesFM 2.5 forecasts in this project.
---

# TimesFM forecasting in prom-timesfm-forecaster

Use this skill when the user is adding a new target, tuning forecast quality,
debugging a "forecast is bad" report, or sizing capacity.

## The metric schema is sacred

Every target produces five families. Names are constructed mechanically:

```
<target.name>_forecast                              {forecast_offset_s, ...labels}
<target.name>_forecast_p10                          {forecast_offset_s, ...labels}
<target.name>_forecast_p50                          {forecast_offset_s, ...labels}
<target.name>_forecast_p90                          {forecast_offset_s, ...labels}
<target.name>_forecast_generated_timestamp_seconds  {...labels}
```

If a user wants different metric names, push back: changing this breaks the
Grafana dashboards, the alerts, and SENTINEL's tool descriptor in one go.
Spec §10 + ADR-0001 are the authority.

## Target declaration shape

```yaml
- name: <prom-name-safe>     # [a-zA-Z_][a-zA-Z0-9_]* — becomes the metric prefix
  promql: <one PromQL>       # MUST wrap counters in rate()/irate()/increase()
  by: [label, label]
  context: 1d                 # human duration OR int seconds
  step: 60s                   # ditto
  horizon: 60                 # integer step count (NOT seconds)
  quantiles: [0.1, 0.5, 0.9]  # default; rarely needs override
```

## Three rules that catch first-time authors

1. **Counters need rate()**. Config validation rejects bare `*_total`
   queries. If the user sees `target ... PromQL references a _total counter
   without rate()`, they need to wrap their counter.

2. **min_context is real**. The preprocessor drops series shorter than 256
   points. `context / step` must comfortably clear that or the target will
   silently produce no forecasts and only show up via the `ForecasterStale`
   alert.

3. **Cardinality math**. `samples_per_push = n_series × (horizon × 4 + 1)`.
   A target with 10k series × horizon 60 = 2.4M samples per push. Pushgateway
   will OOM. Either narrow the `by` clause, raise the `step`, or migrate to
   remote_write (ADR-0002).

## Quantile interpretation

TimesFM 2.5 returns a `(n_series, horizon, 10)` cube where index 0 is the
**mean** and indices 1..9 are deciles p10..p90. Don't confuse "the p50" with
"the mean" — for skewed distributions they diverge.

The `MetricAnomaly_<target>` alert fires when actuals fall outside the
**p10–p90** envelope, not outside ±1σ — this is intentional. Wide envelopes
(low confidence) tolerate larger deviations before alerting; narrow envelopes
(high confidence) are tight. The forecaster doesn't need to be calibrated —
the band carries its own confidence signal.

## When forecasts look "bad"

Common diagnoses, in order of frequency:

1. **Too little context**: `context / step < 512` is borderline. Bump
   `context` to a week if the metric has weekly seasonality.
2. **Counter not wrapped**: covered above; manifests as flat-line forecasts
   following the cumulative sum.
3. **Regime shift**: a recent deploy changed the metric's distribution.
   Forecast will re-converge over the next 1–2 cycles. The alert that fired
   was correct — it surfaced the change.
4. **Multi-modal distribution**: TimesFM zero-shot struggles with bursty
   metrics that have two distinct modes (e.g., business-hours vs
   off-hours, with a flat baseline). Splitting into two PromQL targets
   sometimes helps; sometimes the metric is just hard.

Almost never: TimesFM weights are corrupted. The model is loaded from a
baked image; if the load succeeded once, it'll succeed again.

## Performance heuristics

- Cold model load: 20–60s on CPU, 5–15s on GPU. The service's `/readyz`
  stays 503 until done.
- Per-target inference: ~50ms per series at horizon 60 on CPU. So a target
  with 1000 series takes ~1 minute end-to-end (collect + preprocess +
  inference + push).
- Memory: the model itself is ~1 GB. Per-call input tensor is
  `n_series × max_context × 4` bytes (float32). 1000 series × 2048 context
  ≈ 8 MB.

## When NOT to use this forecaster

- Sub-second metrics: TimesFM's minimum useful step is ~30s.
- Causal / multi-variate forecasts: out of scope (ADR-0001).
- One-off forecasts a human runs interactively: use a notebook with raw
  TimesFM. The platform is for *scheduled* forecasts on declared targets.
