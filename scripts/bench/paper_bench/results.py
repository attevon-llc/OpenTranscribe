"""From a finished benchmark pass to an ``ot-paper-run/v1`` document.

Inputs are the files the existing tools already write: ``benchmark_parallel.py``'s ``metrics.json``
(per file: corpus filename, status, wall seconds and, since PT-3, start and end epoch seconds),
``export_hypotheses.py``'s ``ot-parity-hyp/v1`` files, the telemetry samples of
``bench_parallel.gpu_telemetry`` and the app's ``file_pipeline_timing`` row. Nothing here talks to a
stack, so it is tested with synthetic files.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from bench_parallel import gpu_telemetry as gt

from paper_bench import stages


def result_sha256(hyp_doc: Mapping[str, Any]) -> str:
    """Hash of what a system produced for a recording: words, turns and duration, canonical JSON.

    The system label, commit and run metadata are left out, so the hash is equal exactly when two
    runs gave the same transcript (the identity rate of RQ5 compares these).
    """
    payload = {k: hyp_doc.get(k) for k in ('words', 'turns', 'duration_s')}
    blob = json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return hashlib.sha256(blob.encode('utf-8')).hexdigest()


def file_sha256(path: Path) -> str:
    """sha256 of a file's bytes (the sampler CSV digest in the run document)."""
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _corpus_by_filename(manifest: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {e['filename']: e for e in manifest['files']}


def build_files(
    metrics: Mapping[str, Any],
    manifests: Sequence[Mapping[str, Any]],
    hyp_dirs: Sequence[Path],
    samples: list[gt.TelemetrySample],
    pipeline_timing: Mapping[str, Mapping[str, int]],
    idle_power_w: float | None = None,
) -> list[dict[str, Any]]:
    """One ``files`` entry per uploaded file of the pass, in the order they ran."""
    by_name: dict[str, dict[str, Any]] = {}
    for manifest in manifests:
        by_name.update(_corpus_by_filename(manifest))
    hyps = _load_hyps(hyp_dirs)
    out: list[dict[str, Any]] = []
    for rec in metrics.get('files', []):
        entry = by_name.get(rec['filename'])
        if entry is None:
            raise ValueError(f'{rec["filename"]!r} is in metrics.json but in no corpus manifest')
        wall = rec.get('wall_elapsed_s') if rec.get('status') == 'completed' else None
        row: dict[str, Any] = {
            'recording_id': entry['recording_id'],
            'audio_sha256': entry.get('sha256'),
            'duration_s': float(entry['duration_s']),
            'status': rec.get('status', 'error'),
            'wall_s': wall,
            'rtf': (wall / float(entry['duration_s'])) if wall is not None else None,
        }
        timing = dict(pipeline_timing.get(rec['uuid'], {}))
        row['pipeline_timing_ms'] = timing
        row['stage_s'] = stages.v070_stage_seconds(timing)
        start, end = rec.get('start_epoch_s'), rec.get('end_epoch_s')
        if start is not None and end is not None and samples:
            tele = gt.summarize_window(samples, start, end, idle_power_w)
            row.update({k: v for k, v in tele.items() if k in _TELEMETRY_KEYS and v is not None})
        hyp = hyps.get(entry['recording_id'])
        if hyp is not None:
            row['result_sha256'] = result_sha256(hyp)
        out.append(row)
    return out


_TELEMETRY_KEYS = {
    'peak_vram_process_mib',
    'peak_vram_device_mib',
    'gpu_util_mean',
    'energy_j',
    'energy_incremental_j',
    'energy_method',
    'cpu_s',
    'throttle_flags',
    'load1_max',
}


def _load_hyps(hyp_dirs: Sequence[Path]) -> dict[str, dict[str, Any]]:
    docs: dict[str, dict[str, Any]] = {}
    for directory in hyp_dirs:
        for path in sorted(directory.glob('*.json')) if directory.is_dir() else []:
            doc = json.loads(path.read_text(encoding='utf-8'))
            docs[doc['recording_id']] = doc
    return docs


def write_sampler_csv(path: Path, samples: list[gt.TelemetrySample]) -> str:
    """Write the raw samples and return the file's sha256 (the run document records it)."""
    lines = [
        'timestamp,pci_bus_id,used_mib,process_used_mib,util_pct,temp_c,power_w,sm_mhz,mem_mhz,throttle,load1'
    ]
    for s in samples:
        g = s.gpu
        lines.append(
            f'{s.timestamp:.3f},{g.pci_bus_id},{g.used_mib},{s.process_used_mib},{g.util_pct},'
            f'{g.temp_c},{g.power_w},{g.sm_mhz},{g.mem_mhz},{g.throttle_mask:#x},{s.load1}'
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return file_sha256(path)


def fetch_pipeline_timing(
    db_container: str,
    uuids: Sequence[str],
    run: Any,
) -> dict[str, dict[str, int]]:
    """``file_pipeline_timing`` columns the taxonomy uses, per media file uuid, in one query.

    ``run`` is ``subprocess.run``-compatible (injected so tests need no docker). Column names come
    from ``stages.RECORDED_COLUMNS`` (constants) and every uuid is parsed by ``uuid.UUID``, so nothing
    in the SQL text comes from outside.
    """
    import uuid as uuid_mod

    if not uuids:
        return {}
    ids = ','.join(f"'{uuid_mod.UUID(u)}'" for u in uuids)
    cols = ', '.join(f"'{c}', t.{c}" for c in stages.RECORDED_COLUMNS)
    # Each fragment holds only constant column names or ``uuid.UUID``-parsed values (see above).
    sql = ' '.join(
        [
            f'SELECT m.uuid, json_build_object({cols})',
            'FROM file_pipeline_timing t JOIN media_file m ON m.id = t.file_id',
            f'WHERE m.uuid IN ({ids}) ORDER BY t.dispatch_timestamp_ms',
        ]
    )
    proc = run(
        [
            'docker',
            'exec',
            db_container,
            'psql',
            '-U',
            'postgres',
            '-d',
            'opentranscribe',
            '-At',
            '-F',
            '\t',
            '-c',
            sql,
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    out: dict[str, dict[str, int]] = {}
    for line in proc.stdout.splitlines():
        file_uuid, _, blob = line.partition('\t')
        if not blob:
            continue
        row = json.loads(blob)
        out[file_uuid.strip()] = {k: int(v) for k, v in row.items() if v is not None}
    return out
