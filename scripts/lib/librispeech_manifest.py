"""Write the LibriSpeech test-clean manifest the NeMo reference dumpers read.

scriptrs' ``dev-tools/nemo/dump_ref.py`` and ``stream_ref.py`` read one JSON object per line
from ``/shared/datasets/librispeech-test-clean/manifest.jsonl``: ``id``, ``audio_filepath``,
``duration`` (seconds) and ``text``. This builds it from an extracted OpenSLR SLR12
``test-clean.tar.gz`` with the standard library only, so it runs on the host before any
container exists: the duration comes from each FLAC file's STREAMINFO block.

Rows are sorted by utterance id so every run writes the same file, and the audio paths are
written under ``--prefix`` (where the container mounts the data), not the host path.

    python3 -I scripts/lib/librispeech_manifest.py --root DATA_DIR \
        --prefix /shared/datasets/librispeech-test-clean --out DATA_DIR/manifest.jsonl
"""

from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path

SUBSET = Path('LibriSpeech') / 'test-clean'
# test-clean's utterance count (OpenSLR SLR12); a short count means a truncated extract
EXPECTED_UTTERANCES = 2620
SAMPLE_RATE = 16000


class ManifestError(Exception):
    """The extracted data is not the complete, 16 kHz test-clean subset."""


def flac_streaminfo(path: Path) -> tuple[int, int]:
    """Return ``(sample_rate, total_samples)`` from a FLAC file's STREAMINFO block.

    STREAMINFO is always the first metadata block (FLAC format, section METADATA_BLOCK_STREAMINFO):
    after the 4-byte ``fLaC`` marker and the 4-byte block header, bytes 10..17 of the block hold
    the 20-bit sample rate, 3-bit channels-1, 5-bit bits-per-sample-1 and 36-bit sample count.
    """
    with path.open('rb') as handle:
        head = handle.read(8 + 18)
    if len(head) < 26 or head[:4] != b'fLaC':
        raise ManifestError(f'{path}: not a FLAC file')
    if head[4] & 0x7F != 0:
        raise ManifestError(f'{path}: first metadata block is not STREAMINFO')
    (packed,) = struct.unpack('>Q', head[18:26])
    sample_rate = packed >> 44
    total_samples = packed & ((1 << 36) - 1)
    return sample_rate, total_samples


def build_rows(root: Path, prefix: str) -> list[dict[str, object]]:
    """Collect one manifest row per transcript line under ``root/LibriSpeech/test-clean``."""
    subset = root / SUBSET
    if not subset.is_dir():
        raise ManifestError(f'{subset} does not exist: extract test-clean.tar.gz into {root}')
    rows: list[dict[str, object]] = []
    for transcript in sorted(subset.glob('*/*/*.trans.txt')):
        for line in transcript.read_text(encoding='utf-8').splitlines():
            if not line.strip():
                continue
            utt_id, _, text = line.partition(' ')
            audio = transcript.parent / f'{utt_id}.flac'
            rate, samples = flac_streaminfo(audio)
            if rate != SAMPLE_RATE:
                raise ManifestError(f'{audio}: {rate} Hz, expected {SAMPLE_RATE}')
            relative = audio.relative_to(root).as_posix()
            rows.append(
                {
                    'id': utt_id,
                    'audio_filepath': f'{prefix.rstrip("/")}/{relative}',
                    'duration': samples / rate,
                    # NeMo's LibriSpeech manifests carry lower-case text
                    'text': text.strip().lower(),
                }
            )
    rows.sort(key=lambda row: str(row['id']))
    return rows


def write_manifest(rows: list[dict[str, object]], out: Path, expected: int) -> None:
    """Write ``rows`` as JSON lines, refusing a subset that is not complete."""
    if len(rows) != expected:
        raise ManifestError(f'found {len(rows)} utterances, expected {expected}')
    partial = out.with_suffix(out.suffix + '.partial')
    with partial.open('w', encoding='utf-8') as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + '\n')
    partial.replace(out)


def main(argv: list[str] | None = None) -> int:
    """Write the manifest; return 0, or 1 when the data is incomplete or not 16 kHz FLAC."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--root', type=Path, required=True, help='directory holding LibriSpeech/')
    parser.add_argument('--prefix', required=True, help='where the container mounts --root')
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--expected', type=int, default=EXPECTED_UTTERANCES)
    args = parser.parse_args(argv)
    try:
        rows = build_rows(args.root, args.prefix)
        write_manifest(rows, args.out, args.expected)
    except ManifestError as error:
        print(f'ERROR: {error}', file=sys.stderr)
        return 1
    print(f'wrote {len(rows)} rows to {args.out}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
