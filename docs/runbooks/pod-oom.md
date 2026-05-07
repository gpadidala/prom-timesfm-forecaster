# Runbook: ForecasterPodOOMRisk

## Symptom

Working set > 85% of memory limit for 10 minutes.

## Why it happens

TimesFM 2.5 200M model holds ~1 GB of weights resident. The dominant per-target
memory cost beyond that is the input tensor batch:

    bytes ≈ n_series * max_context * 4 (float32)

A single target with 1000 series at 2048 context = ~8 MB per batch — small.
But 10 targets each with 10000 series at 2048 context = ~800 MB additional.
Combined with PyTorch's compile-time graph + CUDA workspace (when GPU
enabled), it adds up.

## Triage

```bash
# Which pod and how close to the limit?
kubectl -n forecaster top pod -l app.kubernetes.io/name=prom-timesfm

# Per-target series counts (from the most recent worker run)
kubectl -n forecaster logs -l app.kubernetes.io/component=worker --tail=500 \
  | jq 'select(.event == "target") | {target, n_series_in, n_series_out}'
```

## Mitigations (in order)

1. **Bump the limit** if headroom exists on the node:

   ```yaml
   service:
     resources:
       limits:
         memory: 24Gi
   ```

2. **Cap series per target** by tightening the PromQL `by` clause or adding
   a `topk()` selector — fewer series, less RAM.

3. **Coarsen `step`** in `targets.yaml`: 60s → 300s cuts context-tensor
   width 5×.

4. **Lower `max_context`** in `model:` settings (default 2048 → 1024).
   Reduces accuracy slightly but halves per-batch memory.

5. If running both worker and service pods, **disable the service** if you
   only use batch forecasts (`service.enabled: false`).

## When to page

- OOM kill (`Reason: OOMKilled` in pod events) — page on-call immediately.
  Bumping the limit once is fine; recurring OOMs need a real fix from the list above.
