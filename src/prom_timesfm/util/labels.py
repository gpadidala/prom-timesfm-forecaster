"""Helpers for working with Prometheus label dictionaries.

Series identity, deterministic ordering for stable hashing, and the standard
Prometheus serialisation format (``{a="x",b="y"}``).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping

# Prometheus label-name grammar: [a-zA-Z_][a-zA-Z0-9_]*
_LABEL_NAME_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
# Reserved internal labels (cannot be set externally)
_RESERVED_LABELS = frozenset({"__name__", "job", "instance", "forecaster"})


def is_valid_label_name(name: str) -> bool:
    """Return True if ``name`` is a valid Prometheus label identifier."""
    return _LABEL_NAME_RE.fullmatch(name) is not None


def sort_labels(labels: Mapping[str, str]) -> dict[str, str]:
    """Return labels in deterministic key order (for hashing and serialisation)."""
    return {k: labels[k] for k in sorted(labels)}


def labels_to_string(labels: Mapping[str, str]) -> str:
    """Render labels in canonical Prometheus form: ``{a="x",b="y"}``.

    Empty dict renders as ``"{}"``. Values are escaped for embedded quotes
    and backslashes per the Prometheus exposition format.
    """
    if not labels:
        return "{}"
    parts = [f'{k}="{_escape_value(v)}"' for k, v in sort_labels(labels).items()]
    return "{" + ",".join(parts) + "}"


def series_id(labels: Mapping[str, str]) -> str:
    """Return a stable short hex id for a series identified by its labels.

    Useful as a join key when correlating actuals with forecasts.
    """
    canon = labels_to_string(labels)
    return hashlib.sha1(canon.encode("utf-8"), usedforsecurity=False).hexdigest()[:16]


def filter_external_labels(labels: Mapping[str, str]) -> dict[str, str]:
    """Drop reserved internal labels and any with invalid names.

    The writer adds the ``forecaster`` and ``job`` labels itself; collector
    output should not pre-emit them. Returns a fresh dict.
    """
    return {
        k: v
        for k, v in labels.items()
        if k not in _RESERVED_LABELS and is_valid_label_name(k)
    }


def _escape_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
