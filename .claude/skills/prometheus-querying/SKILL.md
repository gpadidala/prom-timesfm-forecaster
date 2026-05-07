---
name: prometheus-querying
description: Idioms for writing forecast-friendly PromQL targets in this project.
---

# PromQL idioms for prom-timesfm-forecaster targets

Use this skill when authoring new forecast targets or debugging "the
collector returns no series" / "the forecast is just a flat line" issues.

## Counter discipline

The forecaster forecasts **rates and gauges**, not raw counters. Config
validation rejects bare `*_total` queries — wrap them:

```yaml
# WRONG — config error: PromQL references a _total counter without rate()
promql: http_requests_total

# RIGHT
promql: rate(http_requests_total[5m])
```

`rate()`, `irate()`, and `increase()` are all accepted. Use `rate()` for
forecasting unless you have a reason — `irate()` is too noisy for the
preprocessor's gap-filling, `increase()` over-counts at boundaries.

## Aggregation alignment

The `by:` clause is informational; the actual labels emitted come from the
PromQL query result. Misalignment doesn't break the forecast — just
confuses readers. Match them.

## Step alignment

The collector aligns `end_time` down to a multiple of `step`. Match `step`
to (or a small multiple of) the underlying scrape interval — otherwise
you'll silently drop samples or stack nulls.

## Histogram percentiles

For latency forecasting, build the percentile in the PromQL itself:

```yaml
- name: api_p99_latency
  promql: |
    histogram_quantile(0.99,
      sum by (service, le) (rate(http_request_duration_seconds_bucket[5m]))
    )
  by: [service]
```

Forecasting raw bucket counts and post-computing the percentile loses the
temporal correlation across buckets.

## Mimir tenancy

If your Prometheus is actually Mimir / Cortex / a multi-tenant fronted
endpoint, set the tenant header in values:

```yaml
prometheus:
  tenant:
    header: X-Scope-OrgID
    id: my-tenant
```

## Debugging "no series matched the query"

1. Run the query in the Prometheus / Mimir UI **with the same `step`
   parameter** the forecaster uses.
2. Check the time window: forecaster queries `[end-context, end]`. If
   `context: 1h` and the metric only has data from 30 minutes ago, empty
   result.
3. A 401/403 surfaces as `CollectorError`, not "no series". So if you see
   "no series", auth is fine — the query itself returns empty.
