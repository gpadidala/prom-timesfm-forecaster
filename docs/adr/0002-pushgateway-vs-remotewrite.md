# ADR-0002: Pushgateway as the default forecast sink

- **Status**: Accepted with documented escape hatch
- **Date**: 2026-05-06
- **Deciders**: gpadidala

## Context

The forecaster needs to write forecast metrics back into Prometheus so
Grafana / Alertmanager / SENTINEL can read them. Two viable transports:

1. **Pushgateway** — gauges held in memory, scraped by Prometheus.
2. **remote_write** — direct ingest into Mimir / Cortex / Thanos Receive.

Each has tradeoffs that matter for our specific shape (forecasts that
**replace** prior samples on every push).

## Decision

Default to **Pushgateway** for the chart. Document `remote_write` as the
upgrade path when cardinality outgrows it (~1 GB Pushgateway memory, see
`docs/runbooks/pod-oom.md`).

## Why Pushgateway by default

- Pushgateway's grouping-key model maps cleanly to "replace all samples for
  this `(target, forecaster)` group" — exactly the semantics we need. We
  don't want stale forecast samples to linger.
- Operationally simple: one extra service, no Mimir tuning required, works
  with any Prometheus.
- Cardinality is **bounded by `n_series × horizon`**, not by time. The
  Pushgateway memory is predictable and observable.
- Compatible with the Prometheus Operator's `ServiceMonitor` workflow.

## Why remote_write is the escape hatch, not the default

- remote_write's model is "append-only stream" — to "replace" a forecast,
  we'd need to either:
  - Push samples with monotonically advancing timestamps (works, but
    every old sample is still ingested somewhere)
  - Use Mimir's `out_of_order_time_window` + Tombstones (complex, vendor-specific)
- Pushgateway is universally supported across Prometheus distributions;
  remote_write endpoints vary in compatibility (Mimir, VictoriaMetrics,
  Cortex, Thanos Receive each have quirks).
- Most users start small. Defaulting to Pushgateway means quickstart works
  with no extra Mimir / Cortex configuration.

## Consequences

**Positive**:

- Quickstart is one less moving part.
- Forecast metrics naturally have a freshness signal
  (`forecaster_target_last_success_timestamp_seconds`) without us needing
  to encode it in the sample timestamps.
- Pushgateway can be backed up / restored as a single state.

**Negative**:

- Pushgateway is a single point of failure for the forecast metrics. We
  mitigate with PDBs and the `ForecasterStale` alert, but the service
  itself is not HA out of the box.
- Memory pressure scales with cardinality. A platform with 10k-series
  targets needs to switch transports.

## Migration to remote_write (future work)

When cardinality demands it, a dedicated `RemoteWriteWriter` will
implement the same `Writer` interface and emit to a Mimir distributor:

```yaml
pushgateway:
  enabled: false
remoteWrite:
  enabled: true
  url: http://mimir-distributor.mimir:8080/api/v1/push
  auth:
    secretRef: prom-timesfm-mimir-auth
```

The forecast metric schema stays identical — only the transport changes.
Operators see no Grafana dashboard or alerting rule churn.
