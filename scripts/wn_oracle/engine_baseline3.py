#!/usr/bin/env python3
r"""Baseline-3 through the Rust engine (LN-D): the app's own request, result mapping and finalize.

``run-baseline3-engine.sh`` starts an engine and calls this; it can also be run by hand against a
running engine. Run it with the backend venv's interpreter (it imports the app's engine client).

    engine_baseline3.py run --grpc 127.0.0.1:8711 --secret-file F --gpu 1 --engine-pid PID \\
        --audio karpathy_full=/scratch/a.wav --audio ES2004a=/scratch/b.wav ... --out RUN_DIR
    engine_baseline3.py hyp --out RUN_DIR
    engine_baseline3.py table --out RUN_DIR --v070 benchmark/results/v080/baseline3/v070-app

``run`` builds each request with ``app.engine_client.request_builder.build_job_request`` from
v0.7.0's coded ``TranscriptionConfig`` defaults (beam 5, language detected, VAD 0.5 / 2000 /
250 / 400 ms, voiceprints and overlap on; gender off: this engine does not serve it), only the
source pointing at the scratch path. It runs every file alone (``solo``), then all at once
(``concurrent``), with ``--align-languages`` asking for word re-timing by forced alignment
(RF-AL), and writes each ``JobResult`` (``results/<mode>/<id>.pb``), the walls and the
peak VRAM of the engine process (``nvidia-smi``, sampled every 0.25 s) to ``run.json``.

``hyp`` maps the solo results with ``job_result_to_raw_inference`` and the CPU finalize stage of
the app (dedup, speaker assignment), and writes ``ot-parity-hyp/v1``: ``hyp/engine`` (the app's
turns) and ``hyp/engine-rawdiar`` (the engine's diarize records as turns, comparable to v0.7.0's
raw sidecar RTTM). It also checks that every concurrent transcript equals its solo one.

``table`` prints the engine beside v0.7.0 and writes ``summary.json``: WER, cpWER, word starts
within 100 ms of the reference, DER, raw-diarization DER, the share of words starting within
20 ms and 100 ms of v0.7.0's same word, stage times, walls, RTF, concurrent wall against the sum
of solo walls, peak VRAM, and ``identity_failures``: every recording whose concurrent transcript
differs from its solo one (contract BI-1). It exits 1 when that list is not empty.
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SYSTEM = 'ot-engine-native'
MODEL = 'whisper-large-v3-turbo'
# v0.7.0's TranscriptionConfig defaults (backend/app/transcription/config.py) as the snapshot the
# request builder reads. request_gender is turned on per run when the engine advertises
# jobs.gender (a verified gender set); the verdicts do not change the transcript or the turns.
SNAPSHOT: dict[str, Any] = {
    'source_language': 'auto',
    'translate_to_english': False,
    'beam_size': 5,
    'vocabulary': None,
    'vad_threshold': 0.5,
    'vad_min_silence_ms': 2000,
    'vad_min_speech_ms': 250,
    'vad_speech_pad_ms': 400,
    'hallucination_silence_threshold': None,
    'repetition_penalty': 1.0,
    'enable_diarization': True,
    'enable_native_embeddings': True,
    'request_gender': False,
    'enable_overlap_detection': True,
    'overlap_min_duration': 0.25,
    'enable_dedup': True,
}


def _app() -> None:
    """Puts the backend on the path; the app's settings want writable data directories."""
    scratch = REPO / '.claude' / 'tmp' / 'engine-baseline3-appenv'
    for key in ('DATA_DIR', 'MODELS_DIR', 'TEMP_DIR'):
        os.environ.setdefault(key, str(scratch / key.lower()))
    sys.path.insert(0, str(REPO / 'backend'))
    sys.path.insert(0, str(REPO / 'scripts'))


class VramPeak(threading.Thread):
    """The largest ``used_memory`` of one process on one card, sampled until stopped."""

    def __init__(self, gpu: int, pid: int) -> None:
        """Sample the engine process `pid` on card `gpu`."""
        super().__init__(daemon=True)
        self.gpu, self.pid, self.peak_mib = gpu, pid, 0
        self._done = threading.Event()

    def run(self) -> None:
        """Poll nvidia-smi until stopped, keeping the process's peak device memory."""
        cmd = [
            'nvidia-smi',
            '-i',
            str(self.gpu),
            '--query-compute-apps=pid,used_memory',
            '--format=csv,noheader,nounits',
        ]
        while not self._done.wait(0.25):
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout
            for line in out.splitlines():
                pid, _, mib = line.partition(',')
                if pid.strip() == str(self.pid) and mib.strip().isdigit():
                    self.peak_mib = max(self.peak_mib, int(mib))

    def stop(self) -> int:
        """Stop sampling and return the peak device memory seen, MiB."""
        self._done.set()
        self.join(timeout=15)
        return self.peak_mib


def _request(
    features: frozenset[str],
    path: str,
    family: str,
    model: str,
    reroute: bool,
    align: tuple[str, ...],
) -> Any:
    from app.engine_client._gen import engine_pb2 as pb
    from app.engine_client.request_builder import EngineJobInputs, build_job_request

    inputs = EngineJobInputs(
        job_id=str(uuid.uuid4()),
        file_ref=str(uuid.uuid4()),
        owner_uuid=str(uuid.uuid4()),
        bucket='unused',
        key='unused',
        snapshot={
            **SNAPSHOT,
            'request_gender': 'jobs.gender' in features,
            'forced_alignment_languages': list(align),
        },
        family=family,
        model=model,
        allow_reroute=reroute,
    )
    req = build_job_request(inputs, secret='baseline3', engine_features=features)
    req.source.CopyFrom(pb.Source(scratch_path=path))
    return req


def _submit(
    client: Any,
    features: frozenset[str],
    path: str,
    ask: argparse.Namespace,
    align: tuple[str, ...],
) -> tuple[Any, float]:
    started = time.perf_counter()
    result = None
    request = _request(features, path, ask.family, ask.model, ask.allow_reroute, align)
    for event in client.submit(request, timeout_s=4 * 3600):
        if event.HasField('result'):
            result = event.result
    if result is None:
        raise SystemExit(f'{path}: the stream ended without a result')
    return result, time.perf_counter() - started


def cmd_run(a: argparse.Namespace) -> int:
    """Run the solo and concurrent jobs against the engine and write the run record."""
    _app()
    from app.engine_client.client import EngineClient

    secret = a.secret_file.read_text().strip()
    client = EngineClient(a.grpc, headers=lambda: {'authorization': f'Bearer {secret}'})
    features = client.capacity()
    align = tuple(sorted({c.strip() for c in a.align_languages.split(',') if c.strip()}))
    if align and 'jobs.align' not in features:
        raise SystemExit(f'--align-languages {",".join(align)}: the engine serves no aligner')
    files = dict(item.split('=', 1) for item in a.audio)
    run: dict[str, Any] = {
        'features': sorted(features),
        'align_languages': list(align),
        'modes': {},
    }
    vram = VramPeak(a.gpu, a.engine_pid)
    vram.start()
    for mode in ('solo', 'concurrent'):
        out = a.out / 'results' / mode
        out.mkdir(parents=True, exist_ok=True)
        walls: dict[str, float] = {}

        def one(rid: str, path: str, out: Path = out, walls: dict[str, float] = walls) -> None:
            result, wall = _submit(client, features, path, a, align)
            (out / f'{rid}.pb').write_bytes(result.SerializeToString())
            walls[rid] = wall

        started = time.perf_counter()
        if mode == 'solo':
            for rid, path in files.items():
                one(rid, path)
        else:
            threads = [threading.Thread(target=one, args=item) for item in files.items()]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            if len(walls) != len(files):
                raise SystemExit('a concurrent job failed (see the traceback above)')
        run['modes'][mode] = {'walls_s': walls, 'total_wall_s': time.perf_counter() - started}
    run['peak_vram_mib'] = vram.stop()
    (a.out / 'run.json').write_text(json.dumps(run, indent=1) + '\n')
    print(json.dumps(run, indent=1))
    return 0


def _load(path: Path) -> Any:
    from app.engine_client._gen import engine_pb2 as pb

    result = pb.JobResult()
    result.ParseFromString(path.read_bytes())
    return result


def _finalized(result: Any, rid: str) -> list[dict]:
    from app.engine_client.mapping import job_result_to_raw_inference
    from app.transcription.engine.stages import _FinalizeStage

    raw = job_result_to_raw_inference(result, task_id=rid, config_snapshot=SNAPSHOT)
    config = SimpleNamespace(transcription_config=SimpleNamespace(enable_dedup=True))
    return _FinalizeStage().run(raw, config).segments


def _doc(rid: str, result: Any, words: list, turns: list, meta: dict) -> dict:
    p = result.provenance
    return {
        'schema': 'ot-parity-hyp/v1',
        'recording_id': rid,
        'system': SYSTEM,
        'system_meta': {
            **meta,
            'asr_provider': p.asr_provider,
            'asr_model': p.asr_model,
            'asr_routing_reason': p.asr_routing_reason,
            'diarization_provider': p.diarization_provider,
        },
        'duration_s': result.audio_duration_s,
        'words': words,
        'turns': turns,
    }


def _same(solo: Any, together: Any) -> dict[str, Any]:
    """Compare a concurrent result with its solo run.

    Reports whether the text is identical, and how many words moved and by how much (times are
    rounded to 10 ms).
    """
    a = [w for s in solo.segments for w in s.words]
    b = [w for s in together.segments for w in s.words]
    texts = [s.text for s in solo.segments] == [s.text for s in together.segments]
    same_words = [w.word for w in a] == [w.word for w in b]
    moved = [
        abs(x.start_s - y.start_s) for x, y in zip(a, b, strict=False) if x.start_s != y.start_s
    ]
    return {
        'identical': list(solo.segments) == list(together.segments),
        'text_identical': texts and same_words,
        'words': len(a),
        'words_moved': len(moved),
        'max_start_shift_s': max(moved, default=0.0),
    }


def identity_failures(identity: dict[str, Any]) -> list[str]:
    """List what breaks contract BI-1 in an ``identity.json``.

    A recording breaks it when its concurrent transcript is not byte-identical to its solo one, or
    has no concurrent transcript to compare. Keys with a colon (``<id>:stage_s``) are timings, not recordings. An empty identity is a
    failure too: a gate that compared nothing must not pass.
    """
    recordings = {k: v for k, v in identity.items() if ':' not in k}
    if not recordings:
        return ['no recording was compared']
    out = []
    for rid, same in sorted(recordings.items()):
        if same is None:
            out.append(f'{rid}: no concurrent transcript to compare')
        elif not same['identical']:
            out.append(
                f'{rid}: concurrent differs from solo ({same["words_moved"]} of {same["words"]} '
                f'words moved, up to {same["max_start_shift_s"]:.3f} s'
                f'{"" if same["text_identical"] else ", text differs"})'
            )
    return out


def cmd_hyp(a: argparse.Namespace) -> int:
    """Write each recording's hypothesis in the scorer's format from a finished run."""
    _app()
    from export_hypotheses import _turns, _words

    commit = subprocess.run(
        ['git', '-C', str(REPO), 'rev-parse', 'HEAD'], capture_output=True, text=True, check=True
    ).stdout.strip()
    identity = {}
    for path in sorted((a.out / 'results' / 'solo').glob('*.pb')):
        rid = path.stem
        solo = _load(path)
        together = a.out / 'results' / 'concurrent' / path.name
        identity[rid] = _same(solo, _load(together)) if together.is_file() else None
        segments = _finalized(solo, rid)
        words = _words(segments)
        raw_turns = [
            {'start': r.start_s, 'end': r.end_s, 'speaker': r.speaker} for r in solo.diarize_records
        ]
        for system, turns in (('engine', _turns(segments)), ('engine-rawdiar', raw_turns)):
            out = a.out / 'hyp' / system
            out.mkdir(parents=True, exist_ok=True)
            doc = _doc(rid, solo, words, turns, {'commit': commit, 'turns': system})
            (out / f'{rid}.json').write_text(json.dumps(doc, indent=1) + '\n')
        timings = dict(solo.stage_timings.seconds)
        identity[f'{rid}:stage_s'] = timings
        identity[f'{rid}:speaker_gender'] = {
            label: {'label': g.label, 'confidence': g.confidence, 'windows': g.windows}
            for label, g in sorted(solo.speaker_gender.items())
        }
    (a.out / 'identity.json').write_text(json.dumps(identity, indent=1) + '\n')
    print(json.dumps(identity, indent=1))
    return 1 if identity_failures(identity) else 0


def _norm(w: str) -> str:
    return re.sub(r"[^\w']", '', w.lower())


def start_agreement(ours: list[dict], theirs: list[dict]) -> dict[str, float | int]:
    """Measure how well two word lists agree on word starts.

    Counts words of equal text in a diff of the two lists, and the shares of them whose starts lie
    within 20 ms and within 100 ms of each other.
    """
    a, b = [_norm(w['w']) for w in ours], [_norm(w['w']) for w in theirs]
    near = {0.02: 0, 0.1: 0}
    n = 0
    for block in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks():
        for k in range(block.size):
            x, y = ours[block.a + k], theirs[block.b + k]
            n += 1
            for limit in near:
                near[limit] += abs(float(x['start']) - float(y['start'])) <= limit + 1e-6
    return {
        'words': n,
        'within_20ms': near[0.02] / n if n else 0.0,
        'within_100ms': near[0.1] / n if n else 0.0,
    }


def _score(path: Path, rid: str | None, key: str) -> float | None:
    if not path.is_file():
        return None
    doc = json.loads(path.read_text())
    block = doc['aggregate'] if rid is None else doc['recordings'].get(rid, {})
    return block.get(key, {}).get('value')


def cmd_table(a: argparse.Namespace) -> int:
    """Score the run against v0.7.0 and print the comparison table."""
    run = json.loads((a.out / 'run.json').read_text())
    ids = sorted(run['modes']['solo']['walls_s'])
    v070 = json.loads((a.v070 / 'README.json').read_text())
    scores = a.out / 'scores'
    rows: dict[str, Any] = {}
    for rid in ids:
        ours = json.loads((a.out / 'hyp' / 'engine' / f'{rid}.json').read_text())
        theirs = json.loads((a.v070 / 'hyp' / f'{rid}.json').read_text())
        base = v070['per_file'][rid]
        solo = _load_timing(a.out, rid)
        rows[rid] = {
            'wer': [base['wer'], _score(scores / 'asr_engine.json', rid, 'wer')],
            'cpwer': [base['cpwer'], _score(scores / 'asr_engine.json', rid, 'cpwer')],
            'start_within_100ms': [
                base['pct_word_start_within_100ms'],
                _score(scores / 'asr_engine.json', rid, 'pct_start_within_100ms'),
            ],
            'der_collar0.25': [
                base['der_collar0.25'],
                _score(scores / f'diar_engine_{rid}.json', rid, 'der_collar_0.25'),
            ],
            'raw_der_collar0.25': [
                v070['speaker_bank']['raw_sidecar_diar_scores'].get(rid, {}).get('der_collar_0.25'),
                _score(scores / f'diar_engine-rawdiar_{rid}.json', rid, 'der_collar_0.25'),
            ],
            'start_vs_v070': start_agreement(ours['words'], theirs['words']),
            'wall_s': [base['bench_wall_s'], run['modes']['solo']['walls_s'][rid]],
            'rtf': [base['rtf_wall'], run['modes']['solo']['walls_s'][rid] / base['duration_s']],
            'engine_stage_s': solo,
            'v070_stage_s': v070['stage_timings_from_worker_log'].get(rid),
        }
    identity = json.loads((a.out / 'identity.json').read_text())
    failures = identity_failures(identity)
    pooled = v070['pooled']
    solo_sum = sum(run['modes']['solo']['walls_s'].values())
    rows['pooled'] = {
        'wer': [pooled['wer'], _score(scores / 'asr_engine.json', None, 'wer')],
        'start_within_100ms': [
            pooled['pct_word_start_within_100ms'],
            _score(scores / 'asr_engine.json', None, 'pct_start_within_100ms'),
        ],
        'rtf': [pooled['rtf_wall'], solo_sum / pooled['total_audio_s']],
        'concurrent_wall_s': run['modes']['concurrent']['total_wall_s'],
        'sum_solo_wall_s': solo_sum,
        'peak_vram_mib': run['peak_vram_mib'],
        'concurrent_identical': identity,
        'identity_failures': failures,
    }
    (a.out / 'summary.json').write_text(json.dumps(rows, indent=1) + '\n')
    print(json.dumps(rows, indent=1))
    return 1 if failures else 0


def _load_timing(out: Path, rid: str) -> dict[str, float]:
    return json.loads((out / 'identity.json').read_text()).get(f'{rid}:stage_s', {})


def main(argv: list[str] | None = None) -> int:
    """Dispatch the `run`, `hyp` and `table` commands."""
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('run', help='solo and concurrent jobs against a running engine')
    r.add_argument('--grpc', required=True)
    r.add_argument('--secret-file', type=Path, required=True)
    r.add_argument('--gpu', type=int, required=True)
    r.add_argument('--engine-pid', type=int, required=True)
    r.add_argument('--audio', action='append', required=True, help='<recording id>=<scratch path>')
    r.add_argument(
        '--family',
        choices=('whisper', 'auto', 'parakeet'),
        default='whisper',
        help='the family asked for (default whisper: the LN-D legs)',
    )
    r.add_argument(
        '--model',
        default=None,
        help='an engine model id inside the family (default: whisper-large-v3-turbo for '
        'whisper, the family default otherwise)',
    )
    r.add_argument(
        '--allow-reroute',
        action='store_true',
        help='ON_UNSUPPORTED_REROUTE instead of FAIL (the app sends it for an unnamed model)',
    )
    r.add_argument('--out', type=Path, required=True)
    r.add_argument(
        '--align-languages',
        default='',
        help='comma separated codes for AsrOptions.align_languages (RF-AL); empty: Whisper times',
    )
    h = sub.add_parser('hyp', help='ot-parity-hyp/v1 files through the app finalize')
    h.add_argument('--out', type=Path, required=True)
    t = sub.add_parser('table', help='the engine beside v0.7.0')
    t.add_argument('--out', type=Path, required=True)
    t.add_argument('--v070', type=Path, required=True)
    a = ap.parse_args(argv)
    if a.cmd == 'run' and a.model is None:
        a.model = MODEL if a.family == 'whisper' else ''
    return {'run': cmd_run, 'hyp': cmd_hyp, 'table': cmd_table}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
