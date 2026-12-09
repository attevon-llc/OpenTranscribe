"""The pure parts of ``verify``: shape diff, sampling and the check result type (plan 7.5)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class Check:
    """One verifier item: ``status`` is ``pass``, ``fail`` or ``not-measured`` (never a quiet pass)."""

    name: str
    status: str
    detail: str

    @property
    def ok(self) -> bool:
        """True unless the item failed. A not-measured item is reported, not counted as failure."""
        return self.status != "fail"


def shape_of(value: Any) -> Any:
    """A JSON value's skeleton: keys and types, lists reduced to the shape of their first item."""
    if isinstance(value, dict):
        return {k: shape_of(v) for k, v in sorted(value.items())}
    if isinstance(value, list):
        return [shape_of(value[0])] if value else []
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int | float):
        return "number"
    return "string"


def shape_diff(expected: Any, actual: Any, path: str = "$") -> list[str]:
    """Differences between two skeletons: missing keys, extra keys, changed types.

    ``null`` on either side is compatible with any type (a field the seed filled and a clone left
    empty is not a shape change); an empty list is compatible with any list.
    """
    if expected == "null" or actual == "null":
        return []
    if isinstance(expected, dict) and isinstance(actual, dict):
        out = [f"{path}.{k}: missing" for k in expected if k not in actual]
        out += [f"{path}.{k}: unexpected" for k in actual if k not in expected]
        for k in expected.keys() & actual.keys():
            out += shape_diff(expected[k], actual[k], f"{path}.{k}")
        return out
    if isinstance(expected, list) and isinstance(actual, list):
        return shape_diff(expected[0], actual[0], f"{path}[]") if expected and actual else []
    return [] if expected == actual else [f"{path}: {expected} != {actual}"]


def sample_every(items: list[Any], fraction: float, floor: int = 20, cap: int = 1000) -> list[Any]:
    """An evenly spaced, deterministic sample of ``fraction`` of ``items`` (at least ``floor``)."""
    if not items:
        return []
    want = min(len(items), cap, max(floor, round(len(items) * fraction)))
    step = len(items) / want
    return [items[int(i * step)] for i in range(want)]
