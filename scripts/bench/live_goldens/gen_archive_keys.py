#!/usr/bin/env python3
"""Write the archive key golden: the object keys of a segmented live recording.

The engine writes a live session's audio as raw segments and the API assembles them, so the key
layout is a contract between two implementations: ``engine/crates/ot-engine-live/src/persist``
(Rust) and ``backend/app/services/live/archive_keys.py`` (Python). Both test against this file.
It states the layout here, once, and derives every key from that statement:

* ``live-parts/<file uuid>/<first sample, 12 zero-padded digits>.s16le``: one raw s16le mono
  16 kHz segment; the key is its position in session time, so a listing is in time order.
* ``live-parts/<file uuid>/assembled.wav``: the assembly's work file.
* ``live/<file uuid>/audio.flac``: the assembled recording; ``audio.wav`` is one written before
  FLAC.

The reference is this layout, not a third-party implementation, and neither side's code is read:
a generator that imported one implementation would only prove that implementation equals itself.

    backend/venv/bin/python scripts/bench/live_goldens/gen_archive_keys.py [--check]
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, cast

import golden_io
import refs

OUT = refs.REPO / 'engine' / 'crates' / 'ot-engine-live' / 'tests' / 'fixtures'
COMMAND = 'backend/venv/bin/python scripts/bench/live_goldens/gen_archive_keys.py'
PARTS_ROOT = 'live-parts'
ARCHIVE_ROOT = 'live'
SEGMENT_EXTENSION = '.s16le'
SAMPLE_RATE = 16000
DIGITS = 12
FILE_UUID = '0b2c7d1e-5f3a-4c8b-9d2e-1a6f4b8c3e57'
#: The first segment, one ten seconds in, and the largest index the digits can hold.
FIRST_SAMPLES = (0, 10 * SAMPLE_RATE, 10**DIGITS - 1)


def segment_key(file_uuid: str, first_sample: int) -> str:
    """The key of the segment whose first sample is ``first_sample``."""
    return f'{PARTS_ROOT}/{file_uuid}/{first_sample:0{DIGITS}d}{SEGMENT_EXTENSION}'


def unparseable(file_uuid: str) -> list[str]:
    """Keys that are not segments: other objects of the roots and malformed segment names."""
    parts = f'{PARTS_ROOT}/{file_uuid}'
    good = segment_key(file_uuid, 10 * SAMPLE_RATE)
    return [
        f'{parts}/audio.wav',
        f'{parts}/assembled.wav',
        f'{parts}/{10 * SAMPLE_RATE}{SEGMENT_EXTENSION}',
        f'{parts}/{100 * SAMPLE_RATE:0{DIGITS + 1}d}{SEGMENT_EXTENSION}',
        f'{parts}/{10 * SAMPLE_RATE // 10:0{DIGITS - 1}d}a{SEGMENT_EXTENSION}',
        f'{PARTS_ROOT}/not-a-uuid/{10 * SAMPLE_RATE:0{DIGITS}d}{SEGMENT_EXTENSION}',
        f'{ARCHIVE_ROOT}/{file_uuid}/{10 * SAMPLE_RATE:0{DIGITS}d}{SEGMENT_EXTENSION}',
        f'{good}.tmp',
    ]


def build(_refs_dir: Path) -> dict[str, dict[str, Any]]:
    """Returns the golden document, keyed by file name."""
    doc = {
        **refs.provenance([], Path(__file__).resolve(), COMMAND, {}),
        'parts_root': PARTS_ROOT,
        'archive_root': ARCHIVE_ROOT,
        'segment_extension': SEGMENT_EXTENSION,
        'sample_rate': SAMPLE_RATE,
        'digits': DIGITS,
        'cases': [
            {'file_uuid': FILE_UUID, 'first_sample': n, 'key': segment_key(FILE_UUID, n)}
            for n in FIRST_SAMPLES
        ],
        'prefixes': {
            'file_uuid': FILE_UUID,
            'parts': f'{PARTS_ROOT}/{FILE_UUID}/',
            'archive': f'{ARCHIVE_ROOT}/{FILE_UUID}/',
            'archive_key': f'{ARCHIVE_ROOT}/{FILE_UUID}/audio.flac',
            'wav_archive_key': f'{ARCHIVE_ROOT}/{FILE_UUID}/audio.wav',
            'work_key': f'{PARTS_ROOT}/{FILE_UUID}/assembled.wav',
        },
        'unparseable': unparseable(FILE_UUID),
    }
    return {'archive_keys_golden.json': doc}


def main(argv: list[str] | None = None) -> int:
    """Generates or checks the golden; returns the exit code."""
    return cast(int, golden_io.main(__doc__ or '', OUT, build, COMMAND, argv))


if __name__ == '__main__':
    sys.exit(main())
