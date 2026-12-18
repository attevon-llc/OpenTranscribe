"""Dataclasses and validating loaders for the parity schemas (plan section 3.0).

* ``ot-parity-hyp/v1``: one engine's words and turns for one recording.
* ``ot-parity-ref/v1``: the reference words, RTTM pointer and scored region for one recording.
* ``ot-parity-score/v1``: scorer output; built in ``report.py``.
* ``ot-parity-cluster-hyp/v1``: one clustering of bank vectors (``cluster_io.py``).
* ``ot-speaker-bank-{key,rows,labels}/v1``: the speaker bank's three document kinds; the ids live
  here, the validators in ``scripts/bench/speaker_bank/``.
* ``ot-vendor-{timeline,cues,items}/v1``: the simulated meeting-vendor speaker timeline, its
  cue-level transcript and the ``Embed`` items planned from it (``scripts/bench/vendor_sim/``, SX-4).

Reference word times may be ``null`` (untimed words); hypothesis word times may not. The loaders
raise :class:`SchemaError` with the offending field named, so a malformed export fails loudly at
load time instead of skewing a metric.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

HYP_SCHEMA = 'ot-parity-hyp/v1'
REF_SCHEMA = 'ot-parity-ref/v1'
SCORE_SCHEMA = 'ot-parity-score/v1'
# The speaker bank (scripts/bench/speaker_bank/): key document, per-vector rows, reference turn labels.
BANK_KEY_SCHEMA = 'ot-speaker-bank-key/v1'
BANK_ROWS_SCHEMA = 'ot-speaker-bank-rows/v1'
BANK_LABELS_SCHEMA = 'ot-speaker-bank-labels/v1'
BANK_ATTRIBUTES_SCHEMA = 'ot-speaker-bank-attributes/v1'
# A clustering of bank vectors: which cluster each (recording, row) was put in (scripts/bench/parity/cluster_io.py).
CLUSTER_HYP_SCHEMA = 'ot-parity-cluster-hyp/v1'
# SX-4: a vendor's speaker timeline simulated from reference turns, with labels only (no audio).
VENDOR_TIMELINE_SCHEMA = 'ot-vendor-timeline/v1'
VENDOR_CUES_SCHEMA = 'ot-vendor-cues/v1'
VENDOR_ITEMS_SCHEMA = 'ot-vendor-items/v1'


class SchemaError(ValueError):
    """A parity document does not match its schema."""


@dataclass(frozen=True, slots=True)
class RefWord:
    """One reference word with optional timing and speaker."""

    w: str
    start: float | None
    end: float | None
    speaker: str | None


@dataclass(frozen=True, slots=True)
class HypWord:
    """One hypothesis word with timing, optional speaker and optional confidence."""

    w: str
    start: float
    end: float
    speaker: str | None
    p: float | None = None


@dataclass(frozen=True, slots=True)
class Turn:
    """One speaker turn in seconds."""

    start: float
    end: float
    speaker: str


@dataclass(frozen=True, slots=True)
class Reference:
    """Ground truth for one recording: words, RTTM turns and the scored region."""

    recording_id: str
    corpus: str
    words: tuple[RefWord, ...]
    turns_rttm: str
    scored_region: tuple[float, float]
    source_dir: Path | None = None


@dataclass(frozen=True, slots=True)
class Hypothesis:
    """A system's output for one recording: words, turns and run metadata."""

    recording_id: str
    system: str
    words: tuple[HypWord, ...]
    turns: tuple[Turn, ...]
    duration_s: float | None
    system_meta: dict[str, Any] = field(default_factory=dict)
    audio_sha256: str | None = None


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


def parse_hypothesis(doc: Any) -> Hypothesis:
    """Validate an ``ot-parity-hyp/v1`` document; words are returned ordered by start (stable)."""
    doc = _check_schema(doc, HYP_SCHEMA)
    words = []
    for i, raw in enumerate(_require(doc, 'words', 'hypothesis')):
        where = f'words[{i}]'
        start, end = _span(raw, where, nullable=False)
        assert start is not None and end is not None
        p = _number(raw.get('p'), f'{where}.p', nullable=True)
        words.append(HypWord(_word_text(raw, where), start, end, _speaker(raw, where), p))
    words.sort(key=lambda w: w.start)
    turns = []
    for i, raw in enumerate(_require(doc, 'turns', 'hypothesis')):
        where = f'turns[{i}]'
        start, end = _span(raw, where, nullable=False)
        assert start is not None and end is not None
        speaker = _speaker(raw, where)
        if speaker is None:
            raise SchemaError(f'{where}.speaker: a turn needs a speaker label')
        turns.append(Turn(start, end, speaker))
    duration = _number(doc.get('duration_s'), 'duration_s', nullable=True)
    meta = doc.get('system_meta') or {}
    return Hypothesis(
        recording_id=str(_require(doc, 'recording_id', 'hypothesis')),
        system=str(_require(doc, 'system', 'hypothesis')),
        words=tuple(words),
        turns=tuple(turns),
        duration_s=duration,
        system_meta=dict(meta),
        audio_sha256=doc.get('audio_sha256'),
    )


def _load_json(path: Path) -> Any:
    try:
        with path.open(encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        raise SchemaError(f'{path}: {exc}') from exc


def load_reference(path: Path) -> Reference:
    """Load and validate a reference file, prefixing errors with its path."""
    try:
        return replace(parse_reference(_load_json(path)), source_dir=path.parent)
    except SchemaError as exc:
        raise SchemaError(f'{path}: {exc}') from exc


def load_hypothesis(path: Path) -> Hypothesis:
    """Load and validate a hypothesis file, prefixing errors with its path."""
    try:
        return parse_hypothesis(_load_json(path))
    except SchemaError as exc:
        raise SchemaError(f'{path}: {exc}') from exc


def _collect[T](source: Path, loader: Any, wanted: set[str] | None) -> dict[str, T]:
    """Load ``source`` (a file, or a directory of ``*.json``) keyed by recording id.

    With ``wanted`` set on a directory, a ``<recording_id>.json`` per wanted id is read directly
    when present, so scoring 16 meetings never parses a 246-file reference tree.
    """
    if source.is_dir():
        direct = [source / f'{rid}.json' for rid in sorted(wanted or ())]
        files = (
            direct if wanted and all(p.is_file() for p in direct) else sorted(source.glob('*.json'))
        )
    else:
        files = [source]
    found: dict[str, T] = {}
    for path in files:
        item = loader(path)
        if item.recording_id in found:
            raise SchemaError(f'{path}: duplicate recording_id {item.recording_id!r}')
        found[item.recording_id] = item
    return found


def load_hypotheses(source: Path, wanted: set[str] | None = None) -> dict[str, Hypothesis]:
    """Load one hypothesis file, or every ``*.json`` in a directory, keyed by recording id."""
    return _collect(source, load_hypothesis, wanted)


def load_references(source: Path, wanted: set[str] | None = None) -> dict[str, Reference]:
    """Load one reference file, or every ``*.json`` in a directory, keyed by recording id."""
    return _collect(source, load_reference, wanted)
