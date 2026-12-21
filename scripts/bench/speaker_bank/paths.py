"""A voiceprint *path*: the per-speaker vectors one producer and pooling gives, in one space.

``KEY[:pooling]`` names a path. A ``speaker`` key is read as stored (reference, v070-native,
v070-pyannote, later rust-speakrs and rust-embed). A ``chunk`` key holds a diarizer's raw stages;
its pooling is ``stored`` (the diarizer's own centroids), or recomputed from the stored tensors:
``pa`` (VBx-weighted), ``pb`` (speakrs' unweighted mean) and the reported variants
``pb_floor`` / ``pb_clean`` (``pooling.py``). The participant, speech seconds and purity of a
chunk speaker come from the key's own exclusive RTTM and the stored labels
(``producers/mapping.py``), the same mapping the ``speaker`` kind stores.

Everything that is compared must be in one space (plan section 4.3): 256-d, unit length, one
model. A key that is not is *refused*, never truncated or renormalised to fit.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from speaker_bank import pooling
from speaker_bank.catalog import Recording
from speaker_bank.errors import BankError
from speaker_bank.exporter import read_labels
from speaker_bank.producers.mapping import map_speakers
from speaker_bank.store import Layout, parse_jsonl, read_tensors

DIM = 256
UNIT_TOLERANCE = 1e-3  # the writer's rule in plan 4.3: norm within 1 +/- 1e-3
SIDECAR_REVISION = 'sidecar-export'  # the v0.7.0 sidecar's ONNX export of the community-1 snapshot
CHUNK_POOLINGS = ('stored', 'pa', *pooling.VARIANTS)


class MissingKeyDataError(BankError):
    """A key has no file for a recording: a leg that has not run yet, not a defect."""


@dataclass(frozen=True, slots=True)
class Speaker:
    """One voiceprint with what the comparison needs to know about it."""

    recording: str
    label: str
    participant: str | None
    speech_s: float
    purity: float
    vector: np.ndarray = field(repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class VoicePath:
    """A named voiceprint path: one key set, pooling and producer, with its speakers."""

    name: str
    key_id: str
    pooling: str
    producer: str
    kind: str
    model: dict[str, Any]
    speakers: tuple[Speaker, ...]

    @property
    def recordings(self) -> list[str]:
        """Return the sorted ids of the recordings the path covers."""
        return sorted({s.recording for s in self.speakers})


def parse_spec(spec: str) -> tuple[str, str | None]:
    """``'key'`` or ``'key:pooling'`` to ``(key_id, pooling or None)``."""
    key_id, _, pool = spec.partition(':')
    return key_id, (pool or None)


def _unit(vectors: np.ndarray, where: str) -> np.ndarray:
    if vectors.ndim != 2 or vectors.shape[1] != DIM:
        raise BankError(
            f'{where}: vectors are {tuple(vectors.shape)}, the voiceprint space is {DIM}-d'
        )
    return np.asarray(vectors, dtype=np.float64)


def _check_unit_norm(vectors: np.ndarray, where: str) -> None:
    norms = np.linalg.norm(vectors, axis=1)
    if not np.all(np.abs(norms - 1.0) <= UNIT_TOLERANCE):
        raise BankError(
            f'{where}: a vector has norm {norms[np.argmax(np.abs(norms - 1))]:.4f}, not 1'
        )


def rttm_turns(rttm: bytes) -> list[tuple[float, float, str]]:
    """Parse RTTM bytes into ``(start, end, speaker)`` turns."""
    out = []
    for line in rttm.decode().splitlines():
        parts = line.split()
        if len(parts) >= 8 and parts[0] == 'SPEAKER':
            start, dur = float(parts[3]), float(parts[4])
            out.append((start, start + dur, parts[7]))
    return out


def _chunk_vectors(
    tensors: dict[str, np.ndarray], pool: str, where: str
) -> tuple[np.ndarray, np.ndarray]:
    """``(unit vectors [K, 256], valid [K])`` of one chunk file under ``pool``."""
    stored = _unit(tensors['centroids'], where)
    count = stored.shape[0]
    if pool == 'stored':
        raw, valid = stored, np.linalg.norm(stored, axis=1) > 0
    elif pool == 'pa':
        raw = pooling.vbx_weighted(
            tensors['embeddings'], tensors['train_chunk_idx'], tensors['train_speaker_idx'],
            tensors['vbx_gamma'], tensors['vbx_pi'],
        )  # fmt: skip # hand-wrapped call kept readable
        raw = _unit(raw, where)
        valid = np.linalg.norm(raw, axis=1) > 0
    else:
        weights = None
        if pool != 'pb':
            if 'segmentation_u8' not in tensors:
                raise BankError(f'{where}: pooling {pool!r} needs the stored segmentation_u8')
            weights = pooling.slot_weights(pool.removeprefix('pb_'), tensors['segmentation_u8'])
        if tensors['embeddings'].shape[-1] != DIM:
            raise BankError(f'{where}: chunk embeddings are not {DIM}-d')
        pooled = pooling.pool_slots(tensors['embeddings'], tensors['hard_clusters'], count, weights)
        raw, valid = pooled.vectors.astype(np.float64), pooled.valid
    norms = np.linalg.norm(raw, axis=1, keepdims=True)
    return raw / np.where(norms > 0, norms, 1.0), valid


def _load_chunk(layout: Layout, key_id: str, pool: str, recs: list[Recording]) -> list[Speaker]:
    out: list[Speaker] = []
    for rec in recs:
        where = f'{key_id}/{rec.key}'
        base = layout.recording_file(key_id, rec.dataset, rec.recording_id, 'safetensors')
        if not base.is_file():
            raise MissingKeyDataError(f'{where}: no file (a leg that has not run: {base})')
        tensors, _ = read_tensors(base)
        rows = parse_jsonl(
            layout.recording_file(key_id, rec.dataset, rec.recording_id, 'rows.jsonl').read_bytes()
        )
        rttm = layout.recording_file(key_id, rec.dataset, rec.recording_id, 'rttm')
        mapping = map_speakers(rttm_turns(rttm.read_bytes()), read_labels(layout, rec))
        vectors, valid = _chunk_vectors(tensors, pool, where)
        for row in rows:
            i = row['row']
            if not valid[i]:
                continue
            info = mapping.get(row['sys_speaker'], {})
            out.append(
                Speaker(
                    rec.key, row['sys_speaker'], info.get('participant_id'),
                    float(info.get('speech_s', 0.0)), float(info.get('purity', 0.0)), vectors[i],
                )
            )  # fmt: skip # hand-wrapped call kept readable
    return out


def _load_speaker(layout: Layout, key_id: str, recs: list[Recording]) -> list[Speaker]:
    out: list[Speaker] = []
    for rec in recs:
        where = f'{key_id}/{rec.key}'
        base = layout.recording_file(key_id, rec.dataset, rec.recording_id, 'safetensors')
        if not base.is_file():
            raise MissingKeyDataError(f'{where}: no file (a leg that has not run: {base})')
        tensors, _ = read_tensors(base)
        vectors = _unit(tensors['vectors'], where)
        _check_unit_norm(vectors, where)
        rows = parse_jsonl(
            layout.recording_file(key_id, rec.dataset, rec.recording_id, 'rows.jsonl').read_bytes()
        )
        for row in rows:
            if row.get('item_kind') == 'probe':
                continue  # a vendor key's probe is one short window, not a voiceprint (SX-4)
            label = (
                row.get('sys_speaker')
                or row.get('ref_speaker')
                or row.get('item_id')
                or str(row['row'])
            )
            out.append(
                Speaker(
                    rec.key, label, row.get('participant_id'), float(row.get('speech_s') or 0.0),
                    float(row.get('map_purity', 1.0)), vectors[row['row']],
                )
            )  # fmt: skip # hand-wrapped call kept readable
    return out


def load_path(layout: Layout, spec: str, recordings: list[Recording]) -> VoicePath:
    """Read ``spec`` for ``recordings``; refuse anything that is not in the voiceprint space."""
    key_id, pool = parse_spec(spec)
    key_path = layout.key_json(key_id)
    if not key_path.is_file():
        raise MissingKeyDataError(f'key {key_id} is not in the bank (a leg that has not run)')
    doc = json.loads(key_path.read_text(encoding='utf-8'))
    ident = doc['identity']
    kind = ident['kind']
    if kind == 'chunk':
        pool = pool or 'stored'
        if pool not in CHUNK_POOLINGS:
            raise BankError(f'unknown pooling {pool!r}; chunk poolings: {CHUNK_POOLINGS}')
        speakers = _load_chunk(layout, key_id, pool, recordings)
    elif kind == 'speaker':
        if pool:
            raise BankError(f'{key_id} is a speaker key: it has no pooling to choose ({pool!r})')
        pool = ident['policy'].get('pooling', 'stored')
        speakers = _load_speaker(layout, key_id, recordings)
    else:
        raise BankError(f'{key_id} is a {kind} key: pool it into a speaker key first')
    name = f'{ident["producer"]}:{key_id[:8]}' + (f':{pool}' if kind == 'chunk' else '')
    return VoicePath(
        name, key_id, pool, ident['producer'], kind, ident['embedding_model'], tuple(speakers)
    )


def _model_id(model: dict[str, Any]) -> tuple[str, str, str | None]:
    """``(family, revision, recipe)`` of a key's embedding model.

    The engine names its model ``repository@revision+recipe`` (``Provenance.diarization_model``,
    ``engine/crates/ot-engine-diar/src/recipe.rs``); a key that stores that string as its revision
    takes its family and recipe from it. Other keys name the family in ``repository`` and record
    no recipe.
    """
    family = model['repository'].removesuffix('/embedding')
    revision = model['revision']
    if '@' in revision:
        family, _, revision = revision.rpartition('@')
    base, _, recipe = revision.partition('+')
    return family, base, recipe or None


def check_same_space(a: VoicePath, b: VoicePath) -> str:
    """Refuse two paths whose model fingerprint differs; return a note on accepted differences.

    The fingerprint is the model family (the community-1 repository, without its component
    suffix), the snapshot revision and, where recorded, the engine's voiceprint recipe. The v0.7.0
    sidecar serves an ONNX export of that snapshot (``sidecar-export``); the bank measured it
    against the reference model, so it is accepted, with a note, beside a real revision. A
    ``rust-speakrs`` key written before ``diar_bank export`` recorded the recipe is accepted beside
    one that names it, with a note: its loader refuses any speakrs that does not compute the
    current recipe (``recipe.rs`` ``check_recipe``).
    """
    (fam_a, rev_a, rec_a), (fam_b, rev_b, rec_b) = _model_id(a.model), _model_id(b.model)
    if fam_a != fam_b:
        raise BankError(f'fingerprint: {a.name} embeds with {fam_a}, {b.name} with {fam_b}')
    if rec_a and rec_b and rec_a != rec_b:
        raise BankError(f'fingerprint: recipe {rec_a} ({a.name}) differs from {rec_b} ({b.name})')
    unnamed = [p for p, r in ((a, rec_a), (b, rec_b)) if r is None]
    note = ''
    if len(unnamed) == 1 and (rec_a or rec_b):
        if unnamed[0].producer != 'rust-speakrs':
            raise BankError(f'fingerprint: {unnamed[0].name} records no voiceprint recipe')
        note = f'{unnamed[0].name} records no recipe; its loader enforces {rec_a or rec_b}'
    if rev_a == rev_b:
        return note
    if SIDECAR_REVISION in (rev_a, rev_b):
        return f'{SIDECAR_REVISION} ONNX export against revision {rev_a if rev_b == SIDECAR_REVISION else rev_b}'
    raise BankError(f'fingerprint: revision {rev_a} ({a.name}) differs from {rev_b} ({b.name})')
