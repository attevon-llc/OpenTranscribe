#!/usr/bin/env python3
r"""Plan the voiceprint items of a diarizer's own turns, for the lite-parity legs B and A2.

For each recording of a set, the exclusive turns of a ``rust-speakrs`` chunk key (leg A, the
GPU diarizer) go through the app's own window rule (``select_windows``, imported from the
backend: group, merge adjacent turns, the five longest of at least 0.5 s) and become one
``voiceprint`` item per system speaker, in the ``ot-vendor-items/v1`` shape
``scripts/bench/vendor_sim/timeline.py items`` writes for vendor turns. ``diar_bank embed``
embeds these items on the CPU (leg B, what a lite install computes for these turns) and on the
card (leg A2, the control that separates the device from the pooling).

Each participant entry carries the system speaker, the reference participant it maps to and the
purity of that mapping (``speaker_bank/producers/mapping.py``), so the vectors pair with leg A by
system label and with the vendor legs by participant. Labels only: no audio is read.

    backend/venv/bin/python scripts/bench/lite_parity/plan_items.py --set xs8 \
        --chunk-key <leg A key_id> --out <scratch dir>/items/system_<key>
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

if __package__ in (None, ''):  # run as a script: put ``scripts/bench`` on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from parity.schema import VENDOR_ITEMS_SCHEMA
from speaker_bank import catalog as catalog_mod
from speaker_bank import store
from speaker_bank.catalog import Recording
from speaker_bank.cli import add_bank_options
from speaker_bank.errors import BankError
from speaker_bank.exporter import read_labels
from speaker_bank.paths import rttm_turns
from speaker_bank.producers.mapping import map_speakers
from vendor_sim import spans as sp
from vendor_sim.items import app_select

SelectFn = Callable[[Sequence[tuple[str, float, float]]], dict[str, list[tuple[float, float]]]]


def plan_recording(
    rec: Recording,
    turns: list[tuple[float, float, str]],
    labels: list[dict[str, Any]],
    *,
    chunk_key: str,
    select: SelectFn = app_select,
) -> dict[str, Any]:
    """The ``ot-vendor-items/v1`` plan of one recording's system turns (voiceprint items only)."""
    mapping = map_speakers(turns, labels)
    chosen = select([(spk, a, b) for a, b, spk in turns])
    participants: dict[str, Any] = {}
    items: list[dict[str, Any]] = []
    for spk in sorted({spk for _, _, spk in turns}):
        windows = chosen.get(spk, [])
        facts = mapping.get(spk, {})
        participants[spk] = {
            'participant_id': facts.get('participant_id'),
            'sys_speaker': spk,
            'members': [facts['participant_id']] if facts.get('participant_id') else [],
            'n_members': 1,
            'purity': facts.get('purity', 0.0),
            'speech_s': sp.rnd(sum(b - a for a, b in windows)),
        }
        if windows:
            items.append(
                {
                    'item_id': spk,
                    'kind': 'voiceprint',
                    'participant': spk,
                    'windows': [[sp.rnd(a), sp.rnd(b)] for a, b in windows],
                }
            )
    return {
        'schema': VENDOR_ITEMS_SCHEMA,
        'recording_id': rec.recording_id,
        'dataset': rec.dataset,
        'recipe': f'system:{chunk_key}',
        'seed': 0,
        'duration_s': rec.duration_s,
        'participants': participants,
        'items': items,
    }


def _rttm(layout: store.Layout, chunk_key: str, rec: Recording) -> list[tuple[float, float, str]]:
    path = layout.recording_file(chunk_key, rec.dataset, rec.recording_id, 'rttm')
    if not path.is_file():
        raise BankError(f'{rec.key}: chunk key {chunk_key} has no RTTM ({path}): run leg A first')
    return rttm_turns(path.read_bytes())


def build_parser() -> argparse.ArgumentParser:
    """Bank options, then the set, the leg A key and the output directory."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    add_bank_options(ap)
    ap.add_argument('--set', default='xs8', help='a named recording set (speaker_bank_sets.json)')
    ap.add_argument('--chunk-key', required=True, help='the rust-speakrs chunk key of leg A')
    ap.add_argument('--out', type=Path, required=True, help='one <recording_id>.items.json each')
    return ap


def main(argv: list[str] | None = None) -> int:
    """Write one plan per recording; exit 1 on a bank error."""
    args = build_parser().parse_args(argv)
    layout = store.Layout((args.root or store.default_root()).resolve())
    try:
        recs = catalog_mod.resolve_set(
            args.set, catalog_mod.load_sets(args.sets), catalog_mod.load_catalog()
        )
        args.out.mkdir(parents=True, exist_ok=True)
        for rec in recs:
            plan = plan_recording(
                rec,
                _rttm(layout, args.chunk_key, rec),
                read_labels(layout, rec),
                chunk_key=args.chunk_key,
            )
            path = args.out / f'{rec.recording_id}.items.json'
            path.write_text(json.dumps(plan, indent=1, sort_keys=True) + '\n')
            print(f'{rec.key}: {len(plan["items"])} voiceprint items -> {path}')
    except BankError as exc:
        print(f'plan_items: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
