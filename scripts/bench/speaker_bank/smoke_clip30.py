#!/usr/bin/env python3
"""Opt-in CPU smoke of the ``reference`` producer on the real 30 s Karpathy clip (not in the suite).

Cuts the Karpathy hand-labelled reference RTTM to the clip's first 30 s, exports labels and the
``turn`` and ``speaker`` vectors into a throw-away bank under ``.claude/tmp/``, verifies it and
prints what came out. Loads the community-1 embedding weights from the local Hugging Face cache
(no network) and runs on the CPU, so it needs the v0.7.0 image (``run-in-v070.sh``) and a few minutes. No synthetic audio.

    scripts/bench/run-in-v070.sh scripts/bench/speaker_bank/smoke_clip30.py [--keep]
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np

if __package__ in (None, ''):  # run as a script: put ``scripts/`` on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from parity.build_word_refs import KARPATHY_DIR

from speaker_bank import exporter, store
from speaker_bank.catalog import Recording
from speaker_bank.labels import parse_rttm
from speaker_bank.producers.reference import ReferenceProducer

CLIP_S = 30.0


def _clipped_rttm(path: Path, out: Path) -> None:
    lines = []
    for turn in parse_rttm(path.read_text(encoding='utf-8')):
        if turn.start < CLIP_S:
            end = min(turn.end, CLIP_S)
            lines.append(
                f'SPEAKER clip30 1 {turn.start:.3f} {end - turn.start:.3f} <NA> <NA> {turn.speaker} <NA> <NA>\n'
            )
    out.write_text(''.join(lines), encoding='utf-8')


def main() -> int:
    """Run the bank end to end on the 30 second clip in a throw-away bank."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument('--keep', action='store_true', help='keep the throw-away bank')
    args = ap.parse_args()
    work = Path(tempfile.mkdtemp(prefix='ot-bank-smoke.', dir=store.REPO_ROOT / '.claude' / 'tmp'))
    try:
        wav = KARPATHY_DIR / 'clip30.wav'
        rttm = work / 'clip30.rttm'
        _clipped_rttm(KARPATHY_DIR / 'reference.rttm', rttm)
        sha = hashlib.sha256(wav.read_bytes()).hexdigest()
        rec = Recording('karpathy', 'clip30', '-', wav, sha, CLIP_S, rttm, acceptance_only=True)
        layout = store.Layout(work / 'bank')
        manifest, keys_path = work / 'bank.sha256', work / 'keys.json'
        exporter.export_labels(layout, manifest, [rec])
        producer = ReferenceProducer(layout, device='cpu')
        report = exporter.export_producer(layout, manifest, producer, [rec])
        print('written:', *report.written, sep='\n  ')
        store.append_manifest(layout, manifest, keys_path)
        problems = store.verify(layout, manifest, keys_path)
        print('verify:', problems or 'clean')
        for kind in ('turn', 'speaker'):
            key_id = producer.key_document(kind)['key_id']
            tensors, _, rows = exporter.load_vectors(layout, key_id, rec)
            vec = tensors['vectors']
            print(
                f'{kind}: {vec.shape} vectors, norms {np.linalg.norm(vec, axis=1).round(4).min()}..'
                f'{np.linalg.norm(vec, axis=1).round(4).max()}, participants '
                f'{sorted({r["participant_id"] for r in rows})}'
            )
        return 1 if problems else 0
    finally:
        if not args.keep:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == '__main__':
    sys.exit(main())
