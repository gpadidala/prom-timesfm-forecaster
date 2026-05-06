"""Configuration: pydantic-settings with YAML overlays and a targets file.

Two sources of truth:

* ``Settings`` — runtime knobs (Prometheus URL, Pushgateway URL, model, OTLP),
  loaded from environment variables (prefix ``PROM_TIMESFM_``) and an optional
  ``config.yaml``.
* ``ForecastTarget`` — declarative list of metrics to forecast, loaded from a
  YAML file (default ``targets.yaml``). Worker iterates over these; the service
  treats them as named presets.

Hard rule HC-11: zero hardcoded values. Every operational knob is exposed.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from prom_timesfm.util.timegrid import parse_duration

# ----------------------------------------------------------------------------
# Auth
# ----------------------------------------------------------------------------


class AuthConfig(BaseModel):
    """Pluggable authentication for Prometheus / Pushgateway endpoints."""

    type: Literal["none", "bearer", "basic", "workload-identity"] = "none"
    token: str | None = None
    username: str | None = None
    password: str | None = None
    # For Azure AD Workload Identity: the audience for the token request.
    audience: str | None = None

    @model_validator(mode="after")
    def _validate_auth_combo(self) -> AuthConfig:
        if self.type == "bearer" and not self.token:
            raise ValueError("auth.type=bearer requires `token`")
        if self.type == "basic" and not (self.username and self.password):
            raise ValueError("auth.type=basic requires `username` and `password`")
        if self.type == "workload-identity" and not self.audience:
            raise ValueError("auth.type=workload-identity requires `audience`")
        return self


# ----------------------------------------------------------------------------
# Endpoint configs
# ----------------------------------------------------------------------------


class PrometheusConfig(BaseModel):
    """Where to read time-series from."""

    url: str = Field(..., description="Base URL, e.g. http://mimir:8080/prometheus")
    auth: AuthConfig = Field(default_factory=AuthConfig)
    timeout_seconds: float = Field(default=30.0, gt=0)
    max_retries: int = Field(default=3, ge=0)
    # Some Mimir / Cortex deployments require an org id header.
    tenant_header: str | None = None
    tenant_id: str | None = None


class PushgatewayConfig(BaseModel):
    """Where to write forecast metrics to."""

    url: str = Field(..., description="host:port (no scheme), e.g. pushgateway:9091")
    auth: AuthConfig = Field(default_factory=AuthConfig)
    job_prefix: str = Field(default="timesfm")


class ModelConfig(BaseModel):
    """TimesFM 2.5 wrapper config — see model.py for compile-time mapping."""

    checkpoint: str = Field(default="google/timesfm-2.5-200m-pytorch")
    # Up to 16384 per upstream; default keeps memory bounded.
    max_context: int = Field(default=2048, ge=128, le=16384)
    max_horizon: int = Field(default=512, ge=1, le=2048)
    device: Literal["auto", "cpu", "cuda"] = "auto"
    normalize_inputs: bool = True
    use_continuous_quantile_head: bool = True
    force_flip_invariance: bool = True
    infer_is_positive: bool = True
    fix_quantile_crossing: bool = True


class TracingConfig(BaseModel):
    enabled: bool = False
    otlp_endpoint: str | None = None
    service_name: str = "prom-timesfm"
    sample_ratio: float = Field(default=1.0, ge=0.0, le=1.0)


class ProfilingConfig(BaseModel):
    enabled: bool = False
    server_address: str | None = None  # pyroscope


# ----------------------------------------------------------------------------
# Forecast targets
# ----------------------------------------------------------------------------


_BARE_COUNTER_RE = "_total"


class ForecastTarget(BaseModel):
    """A single declarative target: a PromQL query to forecast on a schedule.

    Example::

        - name: api_qps
          promql: rate(http_requests_total{service="api"}[5m])
          by: [service, pod]
          context: 1d
          step: 60s
          horizon: 60   # steps -> 1h ahead
    """

    name: str = Field(..., min_length=1, max_length=64)
    promql: str = Field(..., min_length=1)
    by: list[str] = Field(default_factory=list)
    # Either seconds (int) or human form ("1h"); always normalised to int seconds.
    context: int = Field(default=86_400, ge=300)
    step: int = Field(default=60, ge=1)
    horizon: int = Field(default=60, ge=1)
    quantiles: list[float] = Field(default_factory=lambda: [0.1, 0.5, 0.9])

    @field_validator("name")
    @classmethod
    def _name_is_metric_safe(cls, v: str) -> str:
        # Will be embedded as `<name>_forecast` in metric names — must be safe.
        if not v.replace("_", "").isalnum() or v[0].isdigit():
            raise ValueError(
                f"target name {v!r} must match [a-zA-Z_][a-zA-Z0-9_]* "
                "(it becomes part of a Prometheus metric name)"
            )
        return v

    @field_validator("context", "step", mode="before")
    @classmethod
    def _coerce_duration(cls, v: int | str) -> int:
        return parse_duration(v) if isinstance(v, str) else int(v)

    @field_validator("quantiles")
    @classmethod
    def _quantiles_in_range(cls, v: list[float]) -> list[float]:
        for q in v:
            if not 0.0 < q < 1.0:
                raise ValueError(f"quantile {q} must be in (0, 1)")
        return sorted(v)

    @model_validator(mode="after")
    def _validate_promql_counter_safety(self) -> ForecastTarget:
        # A bare *_total counter rarely makes sense as a forecast subject —
        # forecasters should be fed rates. Reject obvious mistakes early.
        # Heuristic: query mentions a `_total` metric without `rate(` /
        # `irate(` / `increase(` enclosing it. False-positive proof
        # (e.g. labels containing "_total") is acceptable — operators can
        # rename or quote-escape if they hit this.
        q = self.promql
        if _BARE_COUNTER_RE in q and not any(fn in q for fn in ("rate(", "irate(", "increase(")):
            raise ValueError(
                f"target {self.name!r}: PromQL references a `_total` counter "
                "without rate()/irate()/increase(). Wrap the counter — forecasting "
                "raw counters is almost always a bug."
            )
        return self


class TargetsFile(BaseModel):
    """Top-level shape of ``targets.yaml``."""

    targets: list[ForecastTarget] = Field(default_factory=list)


# ----------------------------------------------------------------------------
# Top-level Settings
# ----------------------------------------------------------------------------


class Settings(BaseSettings):
    """Root configuration object.

    Environment variables use prefix ``PROM_TIMESFM_`` and ``__`` as the
    nested separator (e.g. ``PROM_TIMESFM_PROMETHEUS__URL``).
    """

    model_config = SettingsConfigDict(
        env_prefix="PROM_TIMESFM_",
        env_nested_delimiter="__",
        case_sensitive=False,
        extra="ignore",
    )

    prometheus: PrometheusConfig
    pushgateway: PushgatewayConfig
    model: ModelConfig = Field(default_factory=ModelConfig)
    tracing: TracingConfig = Field(default_factory=TracingConfig)
    profiling: ProfilingConfig = Field(default_factory=ProfilingConfig)

    targets_file: Path = Field(default=Path("targets.yaml"))
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"


# ----------------------------------------------------------------------------
# Loaders
# ----------------------------------------------------------------------------


def load_yaml(path: Path | str) -> dict[str, Any]:
    """Read a YAML file into a dict, returning ``{}`` for empty files."""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"config file not found: {p}")
    with p.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"{p}: expected a YAML mapping at top level, got {type(data).__name__}")
    return data


def load_settings(yaml_path: Path | str | None = None, **overrides: Any) -> Settings:
    """Build a ``Settings`` from optional YAML + environment + overrides.

    Precedence (highest first): keyword overrides, environment variables,
    YAML file, defaults. YAML keys mirror the model field names.
    """
    base: dict[str, Any] = {}
    if yaml_path is not None:
        base = load_yaml(yaml_path)
    base.update(overrides)
    return Settings(**base)


def load_targets(path: Path | str) -> list[ForecastTarget]:
    """Read targets.yaml and return validated ``ForecastTarget`` instances."""
    raw = load_yaml(path)
    return TargetsFile(**raw).targets


def filter_targets(targets: Sequence[ForecastTarget], names: Sequence[str]) -> list[ForecastTarget]:
    """Return targets whose name is in ``names``, preserving the input order."""
    wanted = set(names)
    return [t for t in targets if t.name in wanted]
