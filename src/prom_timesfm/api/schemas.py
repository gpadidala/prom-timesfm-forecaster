"""Pydantic request/response schemas for the inference service.

The wire format here is the **stable contract** SENTINEL and Grafana datasources
read from. Changing it requires an ADR and a version bump.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator


class HealthResponse(BaseModel):
    status: str
    model_loaded: bool
    model_load_seconds: float | None = None


class ForecastRequest(BaseModel):
    """Single-target ad-hoc forecast request."""

    model_config = ConfigDict(extra="forbid")

    promql: str = Field(..., min_length=1, description="PromQL query, e.g. rate(...)")
    by: list[str] = Field(default_factory=list, description="Optional grouping labels")
    context_seconds: Annotated[int, Field(ge=300, le=86_400 * 30)] = 86_400
    step_seconds: Annotated[int, Field(ge=1, le=3600)] = 60
    horizon_steps: Annotated[int, Field(ge=1, le=2048)] = 60
    quantiles: list[float] = Field(default_factory=lambda: [0.1, 0.5, 0.9])

    @field_validator("quantiles")
    @classmethod
    def _validate_quantiles(cls, v: list[float]) -> list[float]:
        for q in v:
            if not 0.0 < q < 1.0:
                raise ValueError(f"quantile {q} must be in (0, 1)")
        return sorted(v)


class SeriesForecast(BaseModel):
    """Per-series slice of a forecast response."""

    labels: dict[str, str]
    point: list[float]
    p10: list[float]
    p50: list[float]
    p90: list[float]


class ForecastResponse(BaseModel):
    """Top-level shape returned by ``/v1/forecast`` and ``/v1/forecast/batch``."""

    generated_at: datetime
    horizon_steps: int
    step_seconds: int
    series: list[SeriesForecast]


class BatchForecastItem(ForecastRequest):
    """One named entry in a batch request — same shape, plus an id."""

    name: str = Field(..., min_length=1, max_length=64)


class BatchForecastRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[BatchForecastItem] = Field(..., min_length=1, max_length=64)


class BatchForecastResponse(BaseModel):
    results: dict[str, ForecastResponse]


class ErrorResponse(BaseModel):
    error: str
    detail: str | None = None
