"""Oracle inputs for ``oracle_gender.py --set``: speaker bank recordings, sex from the pinned labels.

Each recording becomes the same document the B3 inputs use (``name``, ``rttm`` speaker segments,
``audio``, ``sex``), so the oracle's policy runs unchanged. Sex comes from the bank's
``labels/attributes`` files through ``gender_head.data.read_pinned`` (verified and pinned, never
read raw); an excluded participant has no entry. Standard library plus the bank packages: no torch.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gender_head import data
from speaker_bank import labels
from speaker_bank.catalog import Recording

_NAME = {'M': 'male', 'F': 'female'}


def _sex_by_label(bank: data.BankPaths, dataset: str) -> dict[str, str]:
    rows = [
        json.loads(line)
        for line in data.read_pinned(bank, bank.layout.attributes(dataset)).decode().splitlines()
    ]
    prefix = f'{dataset}:'
    return {
        r['participant_id'].removeprefix(prefix): _NAME[r['sex']] for r in rows if r['sex'] in _NAME
    }


def build_inputs(recordings: Sequence[Recording], bank: data.BankPaths, out: Path) -> list[Path]:
    """Write ``<dataset>_<recording>.json`` per recording under ``out``; return the paths."""
    sex = {d: _sex_by_label(bank, d) for d in sorted({r.dataset for r in recordings})}
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for rec in recordings:
        turns = labels.parse_rttm(rec.reference_rttm.read_text(encoding='utf-8'))
        speakers = sorted({t.speaker for t in turns})
        doc = {
            'name': rec.recording_id,
            'turns': [],
            'rttm': [{'speaker': t.speaker, 'start': t.start, 'end': t.end} for t in turns],
            'audio': str(rec.audio_path),
            'audio_sha256': rec.audio_sha256,
            'sex': {s: sex[rec.dataset][s] for s in speakers if s in sex[rec.dataset]},
        }
        path = out / f'{rec.dataset}_{rec.recording_id}.json'
        path.write_text(json.dumps(doc, indent=2, sort_keys=True) + '\n', encoding='utf-8')
        paths.append(path)
    return paths
