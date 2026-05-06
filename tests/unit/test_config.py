from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from prom_timesfm.config import (
    AuthConfig,
    ForecastTarget,
    PrometheusConfig,
    PushgatewayConfig,
    Settings,
    filter_targets,
    load_settings,
    load_targets,
    load_yaml,
)


class TestAuthConfig:
    def test_default_is_none(self) -> None:
        a = AuthConfig()
        assert a.type == "none"

    def test_bearer_requires_token(self) -> None:
        with pytest.raises(ValidationError):
            AuthConfig(type="bearer")
        a = AuthConfig(type="bearer", token="t")
        assert a.token == "t"

    def test_basic_requires_username_and_password(self) -> None:
        with pytest.raises(ValidationError):
            AuthConfig(type="basic", username="u")
        AuthConfig(type="basic", username="u", password="p")

    def test_workload_identity_requires_audience(self) -> None:
        with pytest.raises(ValidationError):
            AuthConfig(type="workload-identity")
        AuthConfig(type="workload-identity", audience="api://prom")


class TestForecastTarget:
    def test_minimal_valid(self) -> None:
        t = ForecastTarget(
            name="cpu",
            promql='avg(rate(node_cpu_seconds_total[5m])) by (instance)',
        )
        assert t.context == 86_400
        assert t.step == 60
        assert t.horizon == 60
        assert t.quantiles == [0.1, 0.5, 0.9]

    def test_human_durations_normalised(self) -> None:
        t = ForecastTarget(name="x", promql="up", context="1h", step="30s")
        assert t.context == 3600
        assert t.step == 30

    @pytest.mark.parametrize("bad", ["1abc", "kebab-name", "with-dash", "with.dot", ""])
    def test_invalid_metric_safe_name(self, bad: str) -> None:
        with pytest.raises(ValidationError):
            ForecastTarget(name=bad, promql="up")

    def test_quantiles_validated_and_sorted(self) -> None:
        t = ForecastTarget(name="x", promql="up", quantiles=[0.9, 0.1, 0.5])
        assert t.quantiles == [0.1, 0.5, 0.9]
        with pytest.raises(ValidationError):
            ForecastTarget(name="x", promql="up", quantiles=[1.0])
        with pytest.raises(ValidationError):
            ForecastTarget(name="x", promql="up", quantiles=[0.0])

    def test_bare_counter_rejected(self) -> None:
        with pytest.raises(ValidationError, match="counter"):
            ForecastTarget(name="x", promql="http_requests_total")

    def test_rate_wrapped_counter_accepted(self) -> None:
        ForecastTarget(name="x", promql="rate(http_requests_total[5m])")
        ForecastTarget(name="x", promql="irate(http_requests_total[1m])")
        ForecastTarget(name="x", promql="increase(http_requests_total[1h])")


class TestSettings:
    def test_construct_directly(self) -> None:
        s = Settings(
            prometheus=PrometheusConfig(url="http://p:9090"),
            pushgateway=PushgatewayConfig(url="pg:9091"),
        )
        assert s.log_level == "INFO"
        assert s.model.checkpoint == "google/timesfm-2.5-200m-pytorch"

    def test_from_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("PROM_TIMESFM_PROMETHEUS__URL", "http://envprom:9090")
        monkeypatch.setenv("PROM_TIMESFM_PUSHGATEWAY__URL", "envpg:9091")
        monkeypatch.setenv("PROM_TIMESFM_LOG_LEVEL", "DEBUG")
        s = Settings()  # type: ignore[call-arg]
        assert s.prometheus.url == "http://envprom:9090"
        assert s.pushgateway.url == "envpg:9091"
        assert s.log_level == "DEBUG"


class TestLoadYaml:
    def test_reads_dict(self, tmp_path: Path) -> None:
        p = tmp_path / "c.yaml"
        p.write_text("foo: bar\nbaz: 1\n")
        assert load_yaml(p) == {"foo": "bar", "baz": 1}

    def test_empty_file_returns_empty_dict(self, tmp_path: Path) -> None:
        p = tmp_path / "c.yaml"
        p.write_text("")
        assert load_yaml(p) == {}

    def test_missing_file_raises(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError):
            load_yaml(tmp_path / "nope.yaml")

    def test_non_mapping_rejected(self, tmp_path: Path) -> None:
        p = tmp_path / "c.yaml"
        p.write_text("- a\n- b\n")
        with pytest.raises(ValueError, match="mapping"):
            load_yaml(p)


class TestLoadSettings:
    def test_yaml_overlay(self, tmp_path: Path) -> None:
        p = tmp_path / "c.yaml"
        p.write_text(
            "prometheus:\n  url: http://yaml:9090\n"
            "pushgateway:\n  url: yamlpg:9091\n"
            "log_level: WARNING\n"
        )
        s = load_settings(p)
        assert s.prometheus.url == "http://yaml:9090"
        assert s.log_level == "WARNING"

    def test_overrides_take_precedence(self, tmp_path: Path) -> None:
        p = tmp_path / "c.yaml"
        p.write_text("prometheus:\n  url: http://yaml:9090\npushgateway:\n  url: pg:1\n")
        s = load_settings(p, log_level="ERROR")
        assert s.log_level == "ERROR"


class TestLoadTargets:
    def test_loads_list(self, tmp_path: Path) -> None:
        p = tmp_path / "targets.yaml"
        p.write_text(
            "targets:\n"
            "  - name: a\n    promql: up\n"
            "  - name: b\n    promql: rate(http_requests_total[5m])\n"
        )
        ts = load_targets(p)
        assert [t.name for t in ts] == ["a", "b"]

    def test_filter_targets(self) -> None:
        ts = [
            ForecastTarget(name="a", promql="up"),
            ForecastTarget(name="b", promql="up"),
            ForecastTarget(name="c", promql="up"),
        ]
        out = filter_targets(ts, ["b", "c"])
        assert [t.name for t in out] == ["b", "c"]
