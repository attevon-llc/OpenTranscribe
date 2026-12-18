"""Export: compute only the missing (recording, key) pairs and publish them, never overwriting.

The cache key of one recording's file is ``(recording_sha256, key_id)``: the file's place on disk
is ``sets/<key_id>/<dataset>/<recording_id>.*`` and ``key_id`` already covers producer, kind, model
digest, segmentation and policy, so "present on disk" *is* "already computed". A pinned file whose
bytes no longer match the manifest stops the run (exit 1) before anything is computed.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from speaker_bank.catalog import Recording
from speaker_bank.errors import BankError
from speaker_bank.keys import validate_key_document
from speaker_bank.labels import build_labels
from speaker_bank.producers.base import Producer, Product
from speaker_bank.store import (
    Layout,
    dump_json,
    dump_jsonl,
    parse_jsonl,
    publish,
    read_tensors,
    refuse_tampered,
    rows_schema_header,
    tensors_bytes,
    validate_rows,
)

Log = Callable[[str], None]


def _stderr(message: str) -> None:
    print(message, file=sys.stderr)


@dataclass(slots=True)
class Report:
    """Outcome of an export: files written and files skipped."""

    written: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def read_labels(layout: Layout, recording: Recording) -> list[dict[str, Any]]:
    """The stored labels of a recording (exported first, never rebuilt)."""
    path = layout.labels(recording.dataset, recording.recording_id)
    if not path.is_file():
        raise BankError(f'no labels for {recording.key}: run export first ({path})')
    return list(parse_jsonl(path.read_bytes()))


def export_labels(
    layout: Layout, manifest: Path, recordings: list[Recording], log: Log = _stderr
) -> Report:
    """Write the reference labels of each recording once; an existing file is left alone."""
    report = Report()
    for rec in recordings:
        path = layout.labels(rec.dataset, rec.recording_id)
        refuse_tampered(layout, manifest, [path])
        if path.is_file():
            report.skipped.append(layout.relative(path))
            continue
        rows = build_labels(rec, rec.reference_rttm.read_text(encoding='utf-8'))
        publish(layout, path, dump_jsonl(rows))
        report.written.append(layout.relative(path))
        log(f'labels {rec.key}: {len(rows)} turns')
    return report


def _files(layout: Layout, key_id: str, rec: Recording, extras: tuple[str, ...]) -> dict[str, Path]:
    suffixes = ('safetensors', 'rows.jsonl', *extras)
    return {s: layout.recording_file(key_id, rec.dataset, rec.recording_id, s) for s in suffixes}


def _publish_key(layout: Layout, doc: dict[str, Any]) -> None:
    validate_key_document(doc)
    path = layout.key_json(doc['key_id'])
    if path.is_file():
        existing = validate_key_document(json.loads(path.read_text(encoding='utf-8')))
        if existing['identity'] != doc['identity']:
            raise BankError(f'{path} holds a different identity than key {doc["key_id"]}')
        return
    publish(layout, path, dump_json(doc))


def _write_product(
    layout: Layout, doc: dict[str, Any], rec: Recording, product: Product, files: dict[str, Path]
) -> list[str]:
    key_id = doc['key_id']
    kind = doc['identity']['kind']
    rows = [
        {
            **row,
            'kind': kind,
            'key_id': key_id,
            'dataset': rec.dataset,
            'split': rec.split,
            'recording_id': rec.recording_id,
            'recording_sha256': rec.audio_sha256,
        }
        for row in product.rows
    ]
    validate_rows(rows, product.tensors, doc)
    metadata = {
        **rows_schema_header(key_id),
        'recording_id': rec.recording_id,
        'recording_sha256': rec.audio_sha256,
    }
    payloads = {
        'safetensors': tensors_bytes(product.tensors, metadata),
        'rows.jsonl': dump_jsonl(rows),
        **product.files,
    }
    if set(payloads) != set(files):
        raise BankError(f'producer returned files {sorted(payloads)}, key expects {sorted(files)}')
    written = []
    for suffix, path in files.items():
        publish(layout, path, payloads[suffix])
        written.append(layout.relative(path))
    return written


def export_producer(
    layout: Layout,
    manifest: Path,
    producer: Producer,
    recordings: list[Recording],
    log: Log = _stderr,
) -> Report:
    """Compute and publish every missing (recording, kind) of ``producer``; skip what exists."""
    report = Report()
    docs = {kind: producer.key_document(kind) for kind in producer.kinds}
    for doc in docs.values():
        _publish_key(layout, doc)
    for rec in recordings:
        todo: list[str] = []
        for kind in producer.kinds:
            files = _files(layout, docs[kind]['key_id'], rec, producer.extras[kind])
            refuse_tampered(layout, manifest, files.values())
            present = [p.is_file() for p in files.values()]
            if all(present):
                report.skipped.extend(layout.relative(p) for p in files.values())
            elif any(present):
                raise BankError(
                    f'{rec.key} {producer.name}/{kind}: some files exist and some do not; '
                    'a bank file is never overwritten, so remove the partial set by hand'
                )
            else:
                todo.append(kind)
        if not todo:
            continue
        log(f'{producer.name} {rec.key}: computing {", ".join(todo)}')
        products = producer.produce(rec, read_labels(layout, rec), todo)
        for kind in todo:
            files = _files(layout, docs[kind]['key_id'], rec, producer.extras[kind])
            report.written += _write_product(layout, docs[kind], rec, products[kind], files)
    return report


def load_vectors(
    layout: Layout, key_id: str, rec: Recording
) -> tuple[dict[str, np.ndarray], dict[str, str], list[dict[str, Any]]]:
    """``(tensors, metadata, rows)`` of one stored ``turn`` or ``speaker`` file."""
    base = layout.recording_file(key_id, rec.dataset, rec.recording_id, 'safetensors')
    tensors, metadata = read_tensors(base)
    rows = parse_jsonl(
        layout.recording_file(key_id, rec.dataset, rec.recording_id, 'rows.jsonl').read_bytes()
    )
    return tensors, metadata, rows


def missing_pairs(
    layout: Layout, recordings: list[Recording], key_ids: list[str]
) -> dict[str, list[str]]:
    """``{key_id: [recording keys with no complete file set]}`` for ``plan``."""
    out: dict[str, list[str]] = {}
    for key_id in key_ids:
        out[key_id] = [
            rec.key
            for rec in recordings
            if not layout.recording_file(
                key_id, rec.dataset, rec.recording_id, 'safetensors'
            ).is_file()
            or not layout.recording_file(
                key_id, rec.dataset, rec.recording_id, 'rows.jsonl'
            ).is_file()
        ]
    return out
