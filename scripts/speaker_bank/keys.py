"""Key documents: what makes one set of bank vectors different from another.

A *key* names everything that decides the bytes of a recording's vectors: the producer, the kind
of vector, the embedding model (by the sha256 of its weights), the segmentation and the extraction
policy. ``key_id`` is the first 16 hex of the sha256 of the canonical JSON of that identity, so a
new model, policy or producer is a new directory beside the old one and an old key set is never
overwritten (plan A.4.3). Provenance (code commit, host, GPU, date, licence) is recorded in the
same document but is not hashed: running the same extraction on another day is the same key.

``POLICIES`` is the extraction policy per ``policy_version``. A change of extraction behaviour
(window rule, minimum turn, pooling, overlap handling) must add a new version, never edit an old
one: ``test_speaker_bank_keys.py`` pins the digest of every released version.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from parity.schema import BANK_KEY_SCHEMA as KEY_SCHEMA

from speaker_bank.errors import BankError

PRODUCERS = ('reference', 'v070-pyannote', 'v070-native', 'rust-speakrs', 'rust-embed')
KINDS = ('chunk', 'turn', 'speaker')
SYSTEM_PRODUCERS = ('v070-pyannote', 'v070-native', 'rust-speakrs')

# The primary tensor of each kind: ``row`` in rows.jsonl indexes its first axis.
PRIMARY_TENSOR = {'chunk': 'centroids', 'turn': 'vectors', 'speaker': 'vectors'}

IDENTITY_FIELDS = ('producer', 'kind', 'embedding_model', 'segmentation', 'policy')
PROVENANCE_FIELDS = (
    'code_commit',
    'tool_version',
    'host',
    'gpu',
    'created_utc',
    'licence',
    'attribution',
)

_WINDOW = {
    'sample_rate_hz': 16000,
    'window_s': 10.0,
    'window_rule': 'tile_to_10s',
    'repeat_fill_below_window': True,
    'max_tiles': 60,
}

POLICIES: dict[int, dict[str, dict[str, Any]]] = {
    1: {
        'turn': {
            **_WINDOW,
            'policy_version': 1,
            'min_turn_s': 1.0,
            'overlap': 'clean_spans_only',
            'pooling': 'mean_of_unit_window_vectors_then_l2',
            'dtype': 'float32',
        },
        'speaker_reference': {
            **_WINDOW,
            'policy_version': 1,
            'overlap': 'clean_spans_only',
            'pooling': 'clean_speech_weighted_mean_of_unit_turn_vectors_then_l2',
            'dtype': 'float32',
        },
        'speaker_system': {
            **_WINDOW,
            'policy_version': 1,
            'overlap': 'as_produced',
            'pooling': 'diarizer_centroid',
            'dtype': 'float32',
        },
        # The engine's ``Embed`` over the windows the app selects (wave E section 1.4): vectors
        # pooled by the engine, windows chosen by the segmentation named in the key.
        'speaker_embed': {
            **_WINDOW,
            'policy_version': 1,
            'select': 'top5_longest_merged',
            'min_window_s': 0.5,
            'overlap': 'segmentation_as_given',
            'pooling': 'mean_of_unit_window_vectors_then_l2',
            'dtype': 'float32',
        },
        'chunk': {
            'policy_version': 1,
            'sample_rate_hz': 16000,
            'window_s': 10.0,
            'overlap': 'as_produced',
            'pooling': 'none',
            'dtype': 'float32',
        },
    }
}
POLICY_VERSION = max(POLICIES)

# Runtime choices that change the numbers and are therefore part of the identity.
_RUNTIME_FIELDS = ('normalisation', 'math', 'execution', 'step_s')
_NORMALISATIONS = ('none', 'l2')
_MATH = ('fp32', 'tf32', 'n/a')


def canonical_bytes(doc: Any) -> bytes:
    """Sorted keys, compact separators, UTF-8, no trailing newline: the bytes that get hashed."""
    return json.dumps(doc, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()


def make_policy(
    name: str,
    *,
    normalisation: str,
    math: str,
    execution: str,
    step_s: float | None = None,
    version: int = POLICY_VERSION,
) -> dict[str, Any]:
    """The policy block of an identity: the versioned base plus the runtime choices."""
    if name not in POLICIES.get(version, {}):
        raise BankError(f'no policy {name!r} at version {version}')
    if normalisation not in _NORMALISATIONS:
        raise BankError(f'normalisation must be one of {_NORMALISATIONS}, got {normalisation!r}')
    if math not in _MATH:
        raise BankError(f'math must be one of {_MATH}, got {math!r}')
    policy = dict(POLICIES[version][name])
    policy.update(normalisation=normalisation, math=math, execution=execution)
    if step_s is not None:
        policy['step_s'] = step_s
    return policy


def model_ref(
    name: str, repository: str, revision: str, weights_sha256: dict[str, str]
) -> dict[str, Any]:
    """An embedding or segmentation model by what it is: weights are identified by digest."""
    if not weights_sha256 or not all(len(d) == 64 for d in weights_sha256.values()):
        raise BankError(f'model {name!r} needs the sha256 of its weight file(s)')
    return {
        'name': name,
        'repository': repository,
        'revision': revision,
        'weights_sha256': dict(sorted(weights_sha256.items())),
    }


def reference_segmentation(labels_schema: str) -> dict[str, str]:
    """Segmentation of the ``reference`` producer: the reference turns themselves."""
    return {'kind': 'reference-rttm', 'labels': labels_schema}


def identity_of(doc: dict[str, Any]) -> dict[str, Any]:
    """The hashed part of a key document, validated."""
    identity = doc.get('identity')
    if not isinstance(identity, dict) or set(identity) != set(IDENTITY_FIELDS):
        raise BankError(f'identity must have exactly the fields {IDENTITY_FIELDS}')
    if identity['producer'] not in PRODUCERS:
        raise BankError(f'unknown producer {identity["producer"]!r}')
    if identity['kind'] not in KINDS:
        raise BankError(f'unknown kind {identity["kind"]!r}')
    for field in ('embedding_model', 'segmentation', 'policy'):
        if not isinstance(identity[field], dict) or not identity[field]:
            raise BankError(f'identity.{field} must be a non-empty object')
    if 'policy_version' not in identity['policy']:
        raise BankError('identity.policy needs policy_version')
    return identity


def key_id(identity: dict[str, Any]) -> str:
    """First 16 hex of the sha256 of the canonical identity JSON."""
    return hashlib.sha256(canonical_bytes(identity)).hexdigest()[:16]


def key_document(
    identity: dict[str, Any],
    *,
    stages_available: list[str],
    provenance: dict[str, Any],
) -> dict[str, Any]:
    """A complete ``KEY.json``: identity (hashed), stages and provenance (not hashed)."""
    unknown = set(provenance) - set(PROVENANCE_FIELDS)
    if unknown:
        raise BankError(f'unknown provenance fields {sorted(unknown)}')
    doc = {
        'schema': KEY_SCHEMA,
        'key_id': key_id(identity_of({'identity': identity})),
        'identity': identity,
        'stages_available': sorted(stages_available),
        'provenance': provenance,
    }
    return doc


def validate_key_document(doc: Any) -> dict[str, Any]:
    """Check a ``KEY.json`` read from disk: schema id, fields, and that ``key_id`` is the hash."""
    if not isinstance(doc, dict) or doc.get('schema') != KEY_SCHEMA:
        raise BankError(f'schema: expected {KEY_SCHEMA!r}')
    identity = identity_of(doc)
    expected = key_id(identity)
    if doc.get('key_id') != expected:
        raise BankError(
            f'key_id {doc.get("key_id")!r} is not the hash of its identity ({expected})'
        )
    if not isinstance(doc.get('stages_available'), list):
        raise BankError('stages_available must be a list')
    return doc
