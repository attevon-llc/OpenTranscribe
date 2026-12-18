"""Inputs of the cluster scorer: bank rows (the gold labels) and a clustering (the hypothesis).

``--labels`` are speaker-bank ``*.rows.jsonl`` files (``ot-speaker-bank-rows/v1``, one JSON object
per vector, see ``scripts/bench/speaker_bank/store.py``): each row names its recording, its ``row``
index, the participant it belongs to and the speech seconds it stands for. A directory is read
recursively for ``*.rows.jsonl``.

A clustering is an ``ot-parity-cluster-hyp/v1`` document::

    {"schema": "ot-parity-cluster-hyp/v1", "system": "rust-cluster", "key_id": "7af9b7dc8fba0d96",
     "system_meta": {...}, "assignments": [{"recording_id": "ES2004a", "row": 0, "cluster": "c3"}]}

Every labelled row needs exactly one assignment and every assignment a labelled row: a clustering
that skipped vectors, or clustered vectors that were never labelled, is a different experiment and
is refused rather than scored on the intersection.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from parity.schema import CLUSTER_HYP_SCHEMA, SchemaError

ROWS_SUFFIX = '.rows.jsonl'


@dataclass(frozen=True, slots=True)
class LabelRow:
    """One gold-labelled vector."""

    recording_id: str
    row: int
    participant_id: str | None
    speech_s: float
    key_id: str


@dataclass(frozen=True, slots=True)
class ClusterHyp:
    """A clustering of bank vectors, keyed by ``(recording_id, row)``."""

    system: str
    key_id: str | None
    assignments: dict[tuple[str, int], str]
    system_meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Paired:
    """Labelled items with their cluster, in a fixed order; unlabelled rows are counted, not scored."""

    gold: tuple[str, ...]
    pred: tuple[str, ...]
    speech_s: tuple[float, ...]
    recording: tuple[str, ...]
    unlabelled: int
    key_id: str


def _rows_files(path: Path) -> list[Path]:
    if path.is_dir():
        files = sorted(path.rglob(f'*{ROWS_SUFFIX}'))
        if not files:
            raise SchemaError(f'{path}: no *{ROWS_SUFFIX} files')
        return files
    return [path]


def _label_row(raw: Any, where: str) -> LabelRow:
    if not isinstance(raw, dict):
        raise SchemaError(f'{where}: expected a JSON object')
    for name in ('recording_id', 'row', 'key_id', 'speech_s'):
        if raw.get(name) is None:
            raise SchemaError(f'{where}: missing required field {name!r}')
    row, speech = raw['row'], raw['speech_s']
    if isinstance(row, bool) or not isinstance(row, int) or row < 0:
        raise SchemaError(f'{where}.row: expected a non-negative integer, got {row!r}')
    if isinstance(speech, bool) or not isinstance(speech, int | float) or speech < 0:
        raise SchemaError(f'{where}.speech_s: expected seconds >= 0, got {speech!r}')
    participant = raw.get('participant_id')
    if participant is not None and not isinstance(participant, str):
        raise SchemaError(f'{where}.participant_id: expected a string or null')
    return LabelRow(str(raw['recording_id']), row, participant, float(speech), str(raw['key_id']))


def load_label_rows(paths: Sequence[Path]) -> list[LabelRow]:
    """Every row of ``paths``; all rows must belong to one key and be unique per recording."""
    rows: list[LabelRow] = []
    for path in paths:
        for file in _rows_files(path):
            for n, line in enumerate(file.read_text(encoding='utf-8').splitlines(), 1):
                if not line.strip():
                    continue
                try:
                    raw = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise SchemaError(f'{file}:{n}: {exc}') from exc
                rows.append(_label_row(raw, f'{file}:{n}'))
    if not rows:
        raise SchemaError('no label rows')
    keys = {r.key_id for r in rows}
    if len(keys) != 1:
        raise SchemaError(f'label rows come from several keys: {sorted(keys)}')
    ids = [(r.recording_id, r.row) for r in rows]
    if len(set(ids)) != len(ids):
        raise SchemaError('label rows repeat a (recording_id, row)')
    return rows


def parse_cluster_hypothesis(doc: Any) -> ClusterHyp:
    """Validate an ``ot-parity-cluster-hyp/v1`` document."""
    if not isinstance(doc, dict) or doc.get('schema') != CLUSTER_HYP_SCHEMA:
        got = doc.get('schema') if isinstance(doc, dict) else type(doc).__name__
        raise SchemaError(f'schema: expected {CLUSTER_HYP_SCHEMA!r}, got {got!r}')
    assignments: dict[tuple[str, int], str] = {}
    for i, raw in enumerate(doc.get('assignments') or []):
        where = f'assignments[{i}]'
        if not isinstance(raw, dict) or not {'recording_id', 'row', 'cluster'} <= raw.keys():
            raise SchemaError(f'{where}: needs recording_id, row and cluster')
        key = (str(raw['recording_id']), raw['row'])
        if isinstance(key[1], bool) or not isinstance(key[1], int):
            raise SchemaError(f'{where}.row: expected an integer, got {key[1]!r}')
        if key in assignments:
            raise SchemaError(f'{where}: {key} is assigned twice')
        assignments[key] = str(raw['cluster'])
    if not assignments:
        raise SchemaError('assignments: empty')
    if not isinstance(doc.get('system'), str) or not doc['system']:
        raise SchemaError('system: expected a non-empty string')
    return ClusterHyp(
        doc['system'], doc.get('key_id'), assignments, dict(doc.get('system_meta') or {})
    )


def load_cluster_hypothesis(path: Path) -> ClusterHyp:
    """Read and validate a cluster-hypothesis JSON file, naming ``path`` in any error."""
    try:
        return parse_cluster_hypothesis(json.loads(path.read_text(encoding='utf-8')))
    except json.JSONDecodeError as exc:
        raise SchemaError(f'{path}: {exc}') from exc
    except SchemaError as exc:
        raise SchemaError(f'{path}: {exc}') from exc


def hypothesis_document(
    system: str,
    key_id: str | None,
    assignments: Iterable[tuple[str, int, Any]],
    system_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build an ``ot-parity-cluster-hyp/v1`` document from ``(recording_id, row, cluster)``."""
    return {
        'schema': CLUSTER_HYP_SCHEMA,
        'system': system,
        'key_id': key_id,
        'system_meta': system_meta or {},
        'assignments': [
            {'recording_id': rid, 'row': int(row), 'cluster': str(cluster)}
            for rid, row, cluster in sorted(assignments, key=lambda a: (a[0], a[1]))
        ],
    }


def pair(rows: Sequence[LabelRow], hyp: ClusterHyp) -> Paired:
    """Join labels and clustering; a mismatch in either direction is an error."""
    key_id = rows[0].key_id
    if hyp.key_id is not None and hyp.key_id != key_id:
        raise SchemaError(f'clustering is of key {hyp.key_id}, the labels are of key {key_id}')
    wanted = {(r.recording_id, r.row) for r in rows}
    missing = sorted(wanted - hyp.assignments.keys())
    extra = sorted(hyp.assignments.keys() - wanted)
    if missing or extra:
        raise SchemaError(
            f'clustering and labels differ: {len(missing)} labelled rows without a cluster '
            f'(first {missing[:3]}), {len(extra)} assigned rows without a label (first {extra[:3]})'
        )
    scored = [r for r in rows if r.participant_id is not None]
    scored.sort(key=lambda r: (r.recording_id, r.row))
    if not scored:
        raise SchemaError('no row carries a participant_id')
    return Paired(
        gold=tuple(r.participant_id or '' for r in scored),
        pred=tuple(hyp.assignments[(r.recording_id, r.row)] for r in scored),
        speech_s=tuple(r.speech_s for r in scored),
        recording=tuple(r.recording_id for r in scored),
        unlabelled=len(rows) - len(scored),
        key_id=key_id,
    )
