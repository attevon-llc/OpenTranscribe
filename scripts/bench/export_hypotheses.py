#!/usr/bin/env python3
r"""Export a benchmark run's transcripts as ``ot-parity-hyp/v1`` files for the parity scorers.

Reads the uploaded files recorded in a ``benchmark_parallel.py`` ``metrics.json``, maps each
uploaded corpus filename back to its ``recording_id`` through a ``parity_<set>.json`` manifest,
and reads transcript, word times and diarization labels with ONE query per file. Uploaded files
are deleted at the end of a run unless it was started with ``--keep-uploads``; export before
cleanup.

Usage::

    python3 scripts/bench/export_hypotheses.py --db-container otfresh-v080-postgres-1 \
        --run-metrics benchmark/results/v080/<run>/metrics.json \
        --map docs/results/benchmark-corpus/parity_ami_test16.json \
        --system v070-baseline --out benchmark/results/v080/<run>/hyp
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import uuid
from collections.abc import Callable
from pathlib import Path

SCHEMA = 'ot-parity-hyp/v1'
_REPO = Path(__file__).resolve().parents[2]

# One round trip per file: the whole transcript as a single JSON scalar (JSON text never
# contains a raw tab or newline, so db_query's tab/line splitting cannot corrupt it).
_SQL = """
SELECT json_build_object(
  'duration', m.duration, 'file_hash', m.file_hash, 'asr_provider', m.asr_provider,
  'asr_model', m.asr_model, 'diarization_provider', m.diarization_provider,
  'segments', COALESCE((
    SELECT json_agg(json_build_object(
             'start', t.start_time, 'end', t.end_time, 'speaker', sp.name, 'words', t.words)
           ORDER BY t.start_time, t.id)
    FROM transcript_segment t LEFT JOIN speaker sp ON sp.id = t.speaker_id
    WHERE t.media_file_id = m.id), '[]'::json))
FROM media_file m WHERE m.uuid = '{uuid}'
"""

Query = Callable[[str], list[list[str]]]


class ExportError(RuntimeError):
    """The run cannot be exported faithfully; nothing partial is written."""


def _words(segments: list[dict]) -> list[dict]:
    out = []
    for seg in segments:
        for w in seg.get('words') or []:
            out.append(
                {
                    'w': w.get('word', ''),
                    'start': w.get('start'),
                    'end': w.get('end'),
                    'speaker': w.get('speaker') or seg.get('speaker'),
                    'p': w.get('score'),
                }
            )
    return out


def _turns(segments: list[dict]) -> list[dict]:
    return [
        {'start': s['start'], 'end': s['end'], 'speaker': s['speaker']}
        for s in segments
        if s.get('speaker')
    ]


def _fetch(query: Query, file_uuid: str) -> dict:
    try:
        sql = _SQL.format(uuid=uuid.UUID(file_uuid))  # UUID() rejects anything injectable
    except ValueError as exc:
        raise ExportError(f'metrics.json holds a malformed file uuid: {file_uuid!r}') from exc
    rows = query(sql)
    if not rows or not rows[0] or not rows[0][0]:
        raise ExportError(f'no transcript row for uploaded file {file_uuid}')
    row: dict = json.loads(rows[0][0])
    return row


def export_all(
    metrics: dict, corpus_map: dict, system: str, out_dir: Path, query: Query, commit: str
) -> list[Path]:
    """Write one hypothesis file per mapped recording and return the paths."""
    by_name = {e['filename']: e for e in corpus_map['files']}
    chosen: dict[str, tuple[str, dict]] = {}
    for rec in metrics.get('files', []):
        entry = by_name.get(rec['filename'])
        if entry and rec.get('status') == 'completed':
            chosen[entry['recording_id']] = (rec['uuid'], entry)  # latest completed wins
    if not chosen:
        raise ExportError('no completed file in metrics.json matches the corpus map')
    out_dir.mkdir(parents=True, exist_ok=True)
    docs = []
    for recording_id, (file_uuid, entry) in sorted(chosen.items()):
        row = _fetch(query, file_uuid)
        if row.get('file_hash') and row['file_hash'] != entry['sha256']:
            raise ExportError(
                f'{recording_id}: uploaded sha256 {row["file_hash"]} != corpus sha256 {entry["sha256"]}'
            )
        segments = row.get('segments') or []
        docs.append(
            (
                recording_id,
                {
                    'schema': SCHEMA,
                    'recording_id': recording_id,
                    'system': system,
                    'system_meta': {
                        'commit': commit,
                        'asr_provider': row.get('asr_provider'),
                        'asr_model': row.get('asr_model'),
                        'diarization_provider': row.get('diarization_provider'),
                    },
                    'audio_sha256': entry['sha256'],
                    'duration_s': row.get('duration') or entry['duration_s'],
                    'words': _words(segments),
                    'turns': _turns(segments),
                },
            )
        )
    paths = []
    for recording_id, doc in docs:
        path = out_dir / f'{recording_id}.json'
        path.write_text(json.dumps(doc, indent=1) + '\n')
        paths.append(path)
    return paths


def _git_commit() -> str:
    return subprocess.run(
        ['git', '-C', str(_REPO), 'rev-parse', 'HEAD'],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    ).stdout.strip()


def main() -> int:
    """Export the stored transcript hypotheses for a run to a file."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--db-container', required=True)
    parser.add_argument('--run-metrics', type=Path, required=True)
    parser.add_argument('--map', type=Path, required=True, dest='corpus_map')
    parser.add_argument('--system', required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--commit', default='')
    args = parser.parse_args()
    # bench_parallel reads the container at import time.
    os.environ['BENCHMARK_DB_CONTAINER'] = args.db_container
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from bench_parallel.backend_api import db_query

    try:
        paths = export_all(
            json.loads(args.run_metrics.read_text()),
            json.loads(args.corpus_map.read_text()),
            args.system,
            args.out,
            db_query,
            args.commit or _git_commit(),
        )
    except ExportError as exc:
        print(f'export_hypotheses: {exc}', file=sys.stderr)
        return 2
    print(f'wrote {len(paths)} hypotheses to {args.out}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
