# ADR-0001: TimesFM 2.5 only, zero-shot only

- **Status**: Accepted
- **Date**: 2026-05-06
- **Deciders**: gpadidala

## Context

Time-series forecasting on SRE metrics has historically meant per-metric
ARIMA / Prophet / Holt-Winters models, with a long tail of bespoke tuning.
This works for a handful of headline metrics; it does not scale to the
hundreds or thousands a real platform has.

Foundation models for time-series (TimesFM, Chronos, Lag-Llama) provide a
zero-shot path: one trained model, generalising across metric shapes via
in-context learning. TimesFM 2.5 (released by Google in early 2026) is the
strongest of these on the kind of seasonal / spiky / counter-rate signals
SRE metrics produce.

## Decision

1. The only supported model is **TimesFM 2.5** (`google/timesfm-2.5-200m-pytorch`).
2. Use it strictly **zero-shot** — no fine-tuning per metric or per
   environment.
3. Use the breaking 2.5 API exactly as documented in spec §6
   (`TimesFM_2p5_200M_torch.from_pretrained(...).compile(ForecastConfig(...))`).

## Consequences

**Positive**:

- One model loaded once per process; no per-metric state to manage.
- Operators can declare new targets without ML infrastructure.
- The probabilistic envelope (p10–p90) comes for free via the continuous
  quantile head — better than point forecasts for alerting.
- Model weights are baked into the image at build time (HC-7); air-gap
  friendly, no runtime HuggingFace pulls.

**Negative**:

- We are tied to upstream TimesFM releases. If 3.x ships with another
  breaking API, we'll need an ADR-0001 successor.
- Some SRE metrics (very low-volume counters, multi-modal distributions)
  forecast poorly under any zero-shot approach. We accept this — operators
  can still declare them, but should expect wide envelopes.
- The model is ~1 GB resident; the worker pod requires real memory
  (8–16 GB typical). See `docs/runbooks/pod-oom.md` for the math.

## What we explicitly rejected

- **Per-metric ARIMA / Prophet** — operationally unsustainable at fleet scale.
- **Fine-tuning TimesFM** — adds an MLOps layer (training data pipeline,
  validation, retraining cadence) that we don't want in scope. Spec §20
  forbids this.
- **Model swapping at runtime** — single model keeps the metric schema
  stable. Operators get one prediction style; debugging is tractable.
- **Multi-variate / covariate forecasts (XReg)** — TimesFM 2.5 supports
  it, but the cardinality story (which covariate to bind to which series?)
  introduces operational footguns. Stub interface only; revisit in a
  future ADR.
