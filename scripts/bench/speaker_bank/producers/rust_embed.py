"""The ``rust-embed`` producer: speaker vectors from the engine's ``Embed`` call (SX-3, row S-4).

For each system speaker or reference participant of a recording, the windows are chosen by the
app's own rule (``select_windows``: group, merge adjacent turns, the five longest of at least
0.5 s) from the segmentation named in the key, and the engine embeds and pools them
(``backend/app/engine_client/embed.py``, plan Wave E section 1.4). The result is what the Wave E
upgrade writes for an existing library, so it is compared with the diarizer's centroid of the same
speaker (``space.py compare``, row S-4).

Segmentation (part of the key): ``reference-rttm`` (the stored reference turns, clean spans) or
``system:<chunk key_id>`` (that key's exclusive RTTM, mapped to participants as the system
``speaker`` kinds are). A new segmentation is a new key. ``vendor-sim:<recipe slug>`` (a simulated
vendor timeline, SX-4) is the subclass in ``vendor_embed.py``.

This runs where the app and a live engine are: inside the backend container of a stack whose engine
serves the audio. ``Embed`` reads a stored object, so the coordinator first puts each recording at
``--embed-key-template`` in ``--embed-bucket`` (the bank never writes to the store). The reply's
fingerprint must equal the key's revision or the run stops: a vector from another model is never
stored under this key.

The engine's device (``cpu`` for the lite image, ``cuda``) and embedding math (``fp32``, ``tf32``)
are part of the key, as every other producer's ``execution`` and ``math`` are: the lite-parity
study (``scripts/bench/lite_parity/``) compares the two devices over the same segmentation, which
must be two keys. The reply's ``math`` and the engine's card (``AdminService.Capacity``) must match
what the key declares, or nothing is stored.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import numpy as np
from parity.schema import BANK_LABELS_SCHEMA

from speaker_bank.catalog import Recording
from speaker_bank.errors import BankError
from speaker_bank.keys import key_document, make_policy, model_ref, reference_segmentation
from speaker_bank.paths import rttm_turns
from speaker_bank.producers.base import Product
from speaker_bank.producers.community1 import REPOSITORY, provenance
from speaker_bank.producers.mapping import map_speakers
from speaker_bank.store import Layout, sha256_file

_TOOL = 'speaker_bank.rust_embed/1'
_DIM = 256
MODELS_ENV = 'OT_BANK_EMBED_MODELS_DIR'
#: ``(bucket, key, items) -> (results, fingerprint)``; the default is the app's ``embed_items``.
EmbedFn = Callable[[str, str, Sequence[Any]], tuple[Sequence[Any], Any]]
SelectFn = Callable[[Sequence[tuple[str, float, float]]], dict[str, list[tuple[float, float]]]]
#: ``() -> 'cpu' | 'cuda'``: the device the engine embeds on; the default asks the app's client.
DeviceFn = Callable[[], str]
DEVICES = ('cpu', 'cuda')
MATHS = ('fp32', 'tf32')


def _app_embed(bucket: str, key: str, items: Sequence[Any]) -> tuple[Sequence[Any], Any]:
    from app.engine_client.embed import EmbedItem, Priority, embed_items

    request = [EmbedItem(item.ref, tuple(item.windows)) for item in items]
    return embed_items(
        bucket=bucket, key=key, audio_stream_index=None, items=request,
        priority=Priority.BACKFILL, job_id=f'speaker-bank:{key}', deadline_s=900.0,
    )  # fmt: skip # hand-wrapped call kept readable


def _app_device() -> str:
    from app.engine_client.client import get_client

    return 'cuda' if get_client().capacity_reply().HasField('gpu') else 'cpu'


def _app_select(
    segments: Sequence[tuple[str, float, float]],
) -> dict[str, list[tuple[float, float]]]:
    from app.services.voiceprint_upgrade.embed_file import select_windows

    return select_windows(segments)


def pack_speaker_product(
    results: Sequence[Any], make_row: Callable[[Any, int], dict[str, Any]]
) -> Product:
    """The ``speaker`` product of the engine's results: ok vectors, their quality and windows used.

    ``make_row(result, index)`` is the bank row of the result that becomes vector ``index``.
    """
    vectors: list[np.ndarray] = []
    quality: list[float] = []
    used: list[int] = []
    rows: list[dict[str, Any]] = []
    for result in results:
        if result.status != 'ok' or result.vector is None:
            continue
        rows.append(make_row(result, len(vectors)))
        vectors.append(np.asarray(result.vector, dtype=np.float32))
        quality.append(float(result.quality if result.quality is not None else 1.0))
        used.append(int(result.windows_used))
    tensors = {
        'vectors': np.stack(vectors) if vectors else np.zeros((0, _DIM), np.float32),
        'quality': np.asarray(quality, dtype=np.float32),
        'windows_used': np.asarray(used, dtype=np.uint16),
    }
    return Product(tensors, rows)


class _Item:
    """The two fields of the app's ``EmbedItem`` the producer needs, so tests need no app."""

    def __init__(self, ref: str, windows: list[tuple[float, float]]) -> None:
        self.ref, self.windows = ref, windows


class RustEmbedProducer:
    """Speaker-embedding producer that runs the Rust engine over reference or system segmentation."""

    name = 'rust-embed'
    kinds: tuple[str, ...] = ('speaker',)
    extras: dict[str, tuple[str, ...]] = {'speaker': ()}

    def __init__(
        self,
        layout: Layout,
        *,
        segmentation: str,
        models_dir: Path | None,
        model_revision: str,
        bucket: str,
        device: str,
        math: str,
        key_template: str = 'speaker-bank/{dataset}/{recording_id}.wav',
        embed: EmbedFn | None = None,
        select: SelectFn | None = None,
        device_probe: DeviceFn | None = None,
    ) -> None:
        """Store the layout, segmentation, model, the engine's device and math, and the callables."""
        if device not in DEVICES or math not in MATHS:
            raise BankError(f'device must be one of {DEVICES} and math one of {MATHS}')
        self.layout = layout
        self.segmentation = segmentation
        self.models_dir = models_dir
        self.model_revision = model_revision
        self.bucket = bucket
        self.device = device
        self.math = math
        self.key_template = key_template
        self._embed = embed or _app_embed
        self._select = select or _app_select
        self._device_probe = device_probe or _app_device
        self._device_checked = False
        self._check_segmentation(segmentation)

    def _check_segmentation(self, segmentation: str) -> None:
        if segmentation != 'reference-rttm' and not segmentation.startswith('system:'):
            raise BankError(
                f'segmentation must be reference-rttm or system:<key_id>: {segmentation!r}'
            )

    def _weights(self) -> dict[str, str]:
        if self.models_dir is None or not self.models_dir.is_dir():
            raise BankError(f'name the engine embedding model directory with ${MODELS_ENV}')
        files = sorted(self.models_dir.glob('wespeaker*.safetensors'))
        if not files:
            raise BankError(f'no wespeaker*.safetensors under {self.models_dir}')
        return {p.name: sha256_file(p) for p in files}

    def _segmentation_identity(self) -> dict[str, Any]:
        if self.segmentation == 'reference-rttm':
            return dict(reference_segmentation(BANK_LABELS_SCHEMA))
        return {'kind': 'system', 'chunk_key_id': self.segmentation.removeprefix('system:')}

    def key_document(self, kind: str) -> dict[str, Any]:
        """Return the identity document that keys the product of ``kind`` in the bank."""
        identity = {
            'producer': self.name,
            'kind': kind,
            'embedding_model': model_ref(
                'wespeaker-voxceleb-resnet34-LM-engine', f'{REPOSITORY}/embedding',
                self.model_revision, self._weights(),
            ),
            'segmentation': self._segmentation_identity(),
            'policy': make_policy(
                'speaker_embed', normalisation='l2', math=self.math, execution=self.device
            ),
        }  # fmt: skip # hand-aligned literal layout
        return dict(key_document(
            identity, stages_available=['vectors', 'quality', 'windows_used'],
            provenance=provenance(_TOOL),
        ))  # fmt: skip # hand-wrapped call kept readable

    def _segments(
        self, recording: Recording, labels: list[dict[str, Any]]
    ) -> tuple[list[tuple[str, float, float]], dict[str, dict[str, Any]]]:
        """``(segments, info)``: ``(label, start, end)`` and per-label participant facts."""
        if self.segmentation == 'reference-rttm':
            segs = [(r['participant_id'], a, b) for r in labels for a, b in r['clean_spans']]
            names = {r['participant_id']: r['ref_speaker'] for r in labels}
            speech = {p: sum(b - a for q, a, b in segs if q == p) for p in names}
            info = {
                p: {'participant_id': p, 'ref_speaker': names[p], 'speech_s': round(speech[p], 3),
                    'purity': 1.0, 'overlap_s': round(speech[p], 3)}
                for p in names
            }  # fmt: skip # hand-aligned literal layout
            return segs, info
        chunk_key = self.segmentation.removeprefix('system:')
        rttm = self.layout.recording_file(
            chunk_key, recording.dataset, recording.recording_id, 'rttm'
        )
        if not rttm.is_file():
            raise BankError(f'{recording.key}: segmentation key {chunk_key} has no RTTM ({rttm})')
        turns = rttm_turns(rttm.read_bytes())
        return [(spk, a, b) for a, b, spk in turns], map_speakers(turns, labels)

    def embed_checked(self, recording: Recording, items: Sequence[Any]) -> Sequence[Any]:
        """The engine's results for ``items``; a reply from another model, math or device stores nothing."""
        if not self._device_checked:
            found = self._device_probe()
            if found != self.device:
                raise BankError(
                    f'the engine embeds on {found!r}, this key is {self.device!r}: nothing is stored'
                )
            self._device_checked = True
        key = self.key_template.format(
            dataset=recording.dataset, recording_id=recording.recording_id
        )
        results, fingerprint = self._embed(self.bucket, key, items)
        if fingerprint.model_revision != self.model_revision:
            raise BankError(
                f'{recording.key}: the engine embedded with {fingerprint.model_revision!r}, '
                f'this key is {self.model_revision!r}: nothing is stored'
            )
        if fingerprint.math != self.math:
            raise BankError(
                f'{recording.key}: the engine embedded in {fingerprint.math!r}, '
                f'this key is {self.math!r}: nothing is stored'
            )
        return results

    def produce(
        self, recording: Recording, labels: list[dict[str, Any]], kinds: list[str]
    ) -> dict[str, Product]:
        """Embed the speaker segments of ``recording`` and pack them as the ``speaker`` product."""
        if 'speaker' not in kinds:
            return {}
        segments, info = self._segments(recording, labels)
        windows = self._select(segments)
        order = sorted(windows)
        items = [_Item(label, windows[label]) for label in order]
        results = self.embed_checked(recording, items)

        def row(result: Any, index: int) -> dict[str, Any]:
            facts = info.get(result.ref, {})
            return {
                'row': index, 'sys_speaker': None if self.segmentation == 'reference-rttm' else result.ref,
                'participant_id': facts.get('participant_id'), 'ref_speaker': facts.get('ref_speaker'),
                'speech_s': facts.get('speech_s'), 'map_overlap_s': facts.get('overlap_s'),
                'map_purity': facts.get('purity'), 'flags': [],
            }  # fmt: skip # hand-aligned literal layout

        return {'speaker': pack_speaker_product(results, row)}
