"""Dataclasses and validating loaders for the parity schemas (plan section 3.0).

* ``ot-parity-hyp/v1``: one engine's words and turns for one recording.
* ``ot-parity-ref/v1``: the reference words, RTTM pointer and scored region for one recording.
* ``ot-parity-score/v1``: scorer output; built in ``report.py``.

Reference word times may be ``null`` (untimed words); hypothesis word times may not. The loaders
raise :class:`SchemaError` with the offending field named, so a malformed export fails loudly at
load time instead of skewing a metric.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

HYP_SCHEMA = 'ot-parity-hyp/v1'
REF_SCHEMA = 'ot-parity-ref/v1'
SCORE_SCHEMA = 'ot-parity-score/v1'


class SchemaError(ValueError):
    """A parity document does not match its schema."""


@dataclass(frozen=True, slots=True)
class RefWord:
    w: str
    start: float | None
    end: float | None
    speaker: str | None


@dataclass(frozen=True, slots=True)
class Reference:
    recording_id: str
    corpus: str
    words: tuple[RefWord, ...]
    turns_rttm: str
    scored_region: tuple[float, float]


def _number(value: Any, where: str, *, nullable: bool = False) -> float | None:
    if value is None and nullable:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise SchemaError(f'{where}: expected a finite number, got {value!r}')
    return float(value)


def _require(doc: dict[str, Any], key: str, where: str) -> Any:
    if key not in doc:
        raise SchemaError(f'{where}: missing required field {key!r}')
    return doc[key]


def _check_schema(doc: Any, expected: str) -> dict[str, Any]:
    if not isinstance(doc, dict):
        raise SchemaError(f'expected a JSON object for {expected}')
    if doc.get('schema') != expected:
        raise SchemaError(f'schema: expected {expected!r}, got {doc.get("schema")!r}')
    return doc


def _span(raw: dict[str, Any], where: str, *, nullable: bool) -> tuple[float | None, float | None]:
    start = _number(_require(raw, 'start', where), f'{where}.start', nullable=nullable)
    end = _number(_require(raw, 'end', where), f'{where}.end', nullable=nullable)
    if start is not None and end is not None and end < start:
        raise SchemaError(f'{where}: end {end} is before start {start}')
    return start, end


def _speaker(raw: dict[str, Any], where: str) -> str | None:
    value = raw.get('speaker')
    if value is not None and not isinstance(value, str):
        raise SchemaError(f'{where}.speaker: expected a string or null, got {value!r}')
    return value


def _word_text(raw: dict[str, Any], where: str) -> str:
    text = _require(raw, 'w', where)
    if not isinstance(text, str):
        raise SchemaError(f'{where}.w: expected a string, got {text!r}')
    return text


def parse_reference(doc: Any) -> Reference:
    """Validate an ``ot-parity-ref/v1`` document."""
    doc = _check_schema(doc, REF_SCHEMA)
    words = []
    for i, raw in enumerate(_require(doc, 'words', 'reference')):
        where = f'words[{i}]'
        start, end = _span(raw, where, nullable=True)
        words.append(RefWord(_word_text(raw, where), start, end, _speaker(raw, where)))
    region = _require(doc, 'scored_region', 'reference')
    if not isinstance(region, list | tuple) or len(region) != 2:
        raise SchemaError(f'scored_region: expected [start, end], got {region!r}')
    lo, hi = (_number(v, 'scored_region') for v in region)
    assert lo is not None and hi is not None
    if hi <= lo:
        raise SchemaError(f'scored_region: end {hi} must be after start {lo}')
    turns_rttm = _require(doc, 'turns_rttm', 'reference')
    if not isinstance(turns_rttm, str) or not turns_rttm:
        raise SchemaError('turns_rttm: expected a non-empty path string')
    return Reference(
        recording_id=str(_require(doc, 'recording_id', 'reference')),
        corpus=str(_require(doc, 'corpus', 'reference')),
        words=tuple(words),
        turns_rttm=turns_rttm,
        scored_region=(lo, hi),
    )
