"""The ``rust-embed`` producer for simulated vendor timelines (SX-4, leg SX-L4).

Segmentation ``vendor-sim:<recipe slug>``: the windows are not chosen here. ``scripts/vendor_sim/
timeline.py items`` already planned them beside each timeline (``<items dir>/<slug>/<recording>.
items.json``, ``ot-vendor-items/v1``): one voiceprint item per participant by the app's window rule
and up to twelve probe items. Every item goes to the engine's ``Embed`` in one call per recording;
the rows carry the participant, the item kind and the true voice count the multi-voice check is
scored against, and the sha256 of the items file the vectors came from. The model fingerprint is
checked as in ``RustEmbedProducer``: a reply from another model stores nothing.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
from parity.schema import VENDOR_ITEMS_SCHEMA

from speaker_bank.catalog import Recording
from speaker_bank.errors import BankError
from speaker_bank.producers.base import Product
from speaker_bank.producers.rust_embed import EmbedFn, RustEmbedProducer, _Item
from speaker_bank.store import Layout, sha256_bytes

PREFIX = 'vendor-sim:'
_DIM = 256


class VendorSimEmbedProducer(RustEmbedProducer):
    def __init__(
        self, layout: Layout, *, items_dir: Path, embed: EmbedFn | None = None, **kwargs: Any
    ) -> None:
        super().__init__(layout, embed=embed, **kwargs)
        self.items_dir = items_dir
        self.recipe = self.segmentation.removeprefix(PREFIX)

    def _check_segmentation(self, segmentation: str) -> None:
        if not segmentation.startswith(PREFIX) or segmentation == PREFIX:
            raise BankError(f'segmentation must be vendor-sim:<recipe slug>: {segmentation!r}')

    def _segmentation_identity(self) -> dict[str, Any]:
        return {'kind': 'vendor-sim', 'recipe': self.recipe, 'items_schema': VENDOR_ITEMS_SCHEMA}

    def _plan(self, recording: Recording) -> tuple[dict[str, Any], str]:
        path = self.items_dir / self.recipe / f'{recording.recording_id}.items.json'
        if not path.is_file():
            raise BankError(
                f'{recording.key}: no items file {path} (run vendor_sim/timeline.py items)'
            )
        raw = path.read_bytes()
        plan = json.loads(raw)
        if (
            plan.get('schema') != VENDOR_ITEMS_SCHEMA
            or plan.get('recording_id') != recording.recording_id
        ):
            raise BankError(
                f'{path}: not an {VENDOR_ITEMS_SCHEMA} plan of {recording.recording_id}'
            )
        return plan, sha256_bytes(raw)

    def produce(
        self, recording: Recording, _labels: list[dict[str, Any]], kinds: list[str]
    ) -> dict[str, Product]:
        if 'speaker' not in kinds:
            return {}
        plan, digest = self._plan(recording)
        by_id = {item['item_id']: item for item in plan['items']}
        items = [_Item(i['item_id'], [(a, b) for a, b in i['windows']]) for i in plan['items']]
        vectors: list[np.ndarray] = []
        quality: list[float] = []
        used: list[int] = []
        rows: list[dict[str, Any]] = []
        for result in self.embed_checked(recording, items):
            if result.status != 'ok' or result.vector is None:
                continue
            item = by_id[result.ref]
            who = plan['participants'][item['participant']]
            rows.append(
                {
                    'row': len(vectors), 'sys_speaker': None, 'participant_id': who['participant_id'],
                    'ref_speaker': None, 'item_id': item['item_id'], 'item_kind': item['kind'],
                    'n_members': who['n_members'],
                    'speech_s': round(sum(b - a for a, b in item['windows']), 3),
                    'items_sha256': digest, 'flags': [],
                }
            )  # fmt: skip
            vectors.append(np.asarray(result.vector, dtype=np.float32))
            quality.append(float(result.quality if result.quality is not None else 1.0))
            used.append(int(result.windows_used))
        tensors = {
            'vectors': np.stack(vectors) if vectors else np.zeros((0, _DIM), np.float32),
            'quality': np.asarray(quality, dtype=np.float32),
            'windows_used': np.asarray(used, dtype=np.uint16),
        }
        return {'speaker': Product(tensors, rows)}


def build(
    layout: Layout, *, segmentation: str, items_dir: Path | None, **kwargs: Any
) -> VendorSimEmbedProducer:
    if items_dir is None:
        raise BankError('vendor-sim segmentation needs --vendor-items-dir')
    return VendorSimEmbedProducer(layout, segmentation=segmentation, items_dir=items_dir, **kwargs)
