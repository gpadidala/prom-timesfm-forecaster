from __future__ import annotations

import pytest

from prom_timesfm.util.labels import (
    filter_external_labels,
    is_valid_label_name,
    labels_to_string,
    series_id,
    sort_labels,
)


class TestIsValidLabelName:
    @pytest.mark.parametrize("name", ["service", "_internal", "a1", "a_b_c", "_"])
    def test_accepts_valid(self, name: str) -> None:
        assert is_valid_label_name(name)

    @pytest.mark.parametrize("name", ["1abc", "kebab-case", "with.dots", "", " ", "a b"])
    def test_rejects_invalid(self, name: str) -> None:
        assert not is_valid_label_name(name)


class TestSortLabels:
    def test_sorts_alphabetically(self) -> None:
        out = sort_labels({"z": "1", "a": "2", "m": "3"})
        assert list(out.keys()) == ["a", "m", "z"]

    def test_empty_dict(self) -> None:
        assert sort_labels({}) == {}


class TestLabelsToString:
    def test_empty_labels(self) -> None:
        assert labels_to_string({}) == "{}"

    def test_canonical_form(self) -> None:
        s = labels_to_string({"service": "api", "pod": "api-0"})
        assert s == '{pod="api-0",service="api"}'

    def test_escapes_quotes_and_backslashes(self) -> None:
        s = labels_to_string({"k": 'a"b\\c'})
        assert s == '{k="a\\"b\\\\c"}'

    def test_escapes_newlines(self) -> None:
        s = labels_to_string({"k": "line1\nline2"})
        assert s == '{k="line1\\nline2"}'


class TestSeriesId:
    def test_stable_across_key_order(self) -> None:
        a = series_id({"a": "1", "b": "2"})
        b = series_id({"b": "2", "a": "1"})
        assert a == b

    def test_changes_on_value_change(self) -> None:
        assert series_id({"a": "1"}) != series_id({"a": "2"})

    def test_returns_short_hex(self) -> None:
        sid = series_id({"x": "y"})
        assert len(sid) == 16
        int(sid, 16)  # parses as hex


class TestFilterExternalLabels:
    def test_drops_reserved(self) -> None:
        out = filter_external_labels(
            {"service": "api", "__name__": "x", "job": "y", "forecaster": "z"}
        )
        assert out == {"service": "api"}

    def test_drops_invalid_names(self) -> None:
        out = filter_external_labels({"good": "1", "1bad": "2", "bad-name": "3"})
        assert out == {"good": "1"}

    def test_returns_fresh_dict(self) -> None:
        original = {"service": "api"}
        out = filter_external_labels(original)
        out["service"] = "MUTATED"
        assert original["service"] == "api"
