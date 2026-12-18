#!/usr/bin/env python3
r"""AMI-dev ASR rows through a running engine, one per-job model at a time, and their scores.

The tool behind the M4 / REALAPP measurements (WER, RTF, peak VRAM per Whisper model; FP16 against
INT8). It sends the app's own job request (``scripts/bench/wn_oracle/engine_baseline3.py``: v0.7.0
``TranscriptionConfig`` defaults, beam 5, VAD 0.5 / 2000 / 250 / 400 ms) with diarization,
voiceprints and overlap OFF and the language fixed, one file at a time (solo), asking for the model
per job (``asr.model``) with ``allow_reroute`` False, so the engine serves exactly that model or
refuses. A busy engine (``RESOURCE_EXHAUSTED``) is retried like the product's ``RETRY_LATER``, but
bounded: ``--busy-attempts`` tries, each after the engine's hint (``--busy-default-s`` when it gave
none, never more than ``--busy-cap-s``). Run it with the backend venv's interpreter (it imports
the app's engine client). No stack is started: point it at an engine that is already up.

    # one run directory per model under OUT; the engine process id is for the VRAM peak
    scripts/bench/engine-asr-runs.py run --grpc HOST:8711 --secret-file F --audio-root DIR \
        --list ami_dev.tsv --models whisper-base,whisper-large-v3 --out OUT \
        [--engine-pid PID --gpu 1] [--only ES2011a,IS1008b]

    # WER (repo and Whisper normaliser), word timing, RTF and VRAM of finished runs, one JSON
    # line each; writes OUT/<model>/asr.json (asr-sub.json with --recordings)
    scripts/bench/engine-asr-runs.py score --refs benchmark/parity_refs/ami --out OUT \
        --models whisper-base,whisper-large-v3 [--recordings ES2011a,IS1008b]

``--list`` holds one ``<recording id><TAB><duration seconds>`` line per meeting; the audio of a
meeting is ``<audio-root>/<id><audio-suffix>`` (default ``.Mix-Headset.wav``). The model name
``slot`` (``--models slot``) asks for the family's own default model (``--family parakeet`` takes no other). Settings that name
this host come from the environment when the option is not given: ``OT_ENGINE_GRPC``,
``OT_ENGINE_SECRET_FILE``, ``OT_ASR_AUDIO_ROOT``, ``OT_ASR_LIST``, ``OT_ASR_REFS``.

``run`` writes ``OUT/<model>/hyp/<id>.json`` (``ot-parity-hyp/v1``) and ``run.json`` (the wall,
the engine's stage timings and the model that answered per meeting, ``_attempts``, ``_failed``,
``_peak_vram_mib``, ``_ts``), and exits 1 when any meeting failed. ``score`` reads those with
``scripts/bench/score_asr_parity.py --normalizer whisper`` and prints ``rtfx_total`` (audio seconds per
wall second), ``asr_s`` (the engine's own asr stage), ``hyp_words_timed`` (words whose start and
end are numbers with end at or after start) and the retry count. Run on GPU 1 only, with
``CUDA_DEVICE_ORDER=PCI_BUS_ID``. Exit codes: 0 done, 1 a meeting failed or a run is missing, 2 usage.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

HERE = Path(__file__).resolve().parent
#: ``--models`` token for "no per-job model: the engine's default".
SLOT = 'slot'
#: Language and switches this measurement fixes on the app's snapshot.
SNAPSHOT_OVERRIDES: dict[str, Any] = {
    'enable_diarization': False,
    'enable_native_embeddings': False,
    'enable_overlap_detection': False,
}


@dataclass(frozen=True)
class RetryPolicy:
    """How a busy engine is retried: at most ``attempts`` tries, pauses capped at ``cap_s``."""

    attempts: int = 5
    default_pause_s: float = 30.0
    cap_s: float = 120.0


@dataclass
class Submitted:
    """What one meeting came to: a result and its wall, or the error that ended the tries."""

    result: Any
    wall_s: float
    attempts: int
    error: BaseException | None


def make_ask(model: str, family: str = 'whisper') -> SimpleNamespace:
    """The per-job ask: this family and model (``slot`` means the engine's own), never rerouted."""
    return SimpleNamespace(family=family, model='' if model == SLOT else model, allow_reroute=False)


def run_name(model: str) -> str:
    """The directory name of a model's run."""
    return model or SLOT


def busy_pause(retry_after_s: float | None, policy: RetryPolicy) -> float:
    """Seconds to wait after a refusal: the engine's hint (or the default), at most the cap."""
    return min(float(retry_after_s or policy.default_pause_s), policy.cap_s)


def submit_with_retries(
    submit: Callable[[str], tuple[Any, float]],
    path: str,
    policy: RetryPolicy,
    busy_type: type[BaseException],
    fail_types: tuple[type[Exception], ...],
    sleep: Callable[[float], None] = time.sleep,
) -> Submitted:
    """Submit one file, waiting out ``busy_type`` refusals up to ``policy.attempts`` tries.

    An error of ``fail_types`` ends the tries at once (the product spends its retry budget on
    those, a measurement records them); anything else is a bug in the run and propagates. The pause is not taken after the last refusal.
    """
    attempt = 0
    while True:
        attempt += 1
        try:
            result, wall = submit(path)
        except busy_type as busy:
            if attempt < policy.attempts:
                pause = busy_pause(getattr(busy, 'retry_after_s', None), policy)
                print(path, f'busy, retry {attempt} after {pause:.0f}s', flush=True)
                sleep(pause)
                continue
            return Submitted(None, 0.0, attempt, busy)
        except fail_types as other:
            return Submitted(None, 0.0, attempt, other)
        return Submitted(result, wall, attempt, None)


def parse_meetings(text: str) -> list[tuple[str, float]]:
    """``<id><TAB><duration seconds>`` lines; blank lines are skipped."""
    out = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        rid, tab, duration = line.partition('\t')
        if not tab or not rid.strip():
            raise ValueError(f'line {number}: want <id><TAB><duration seconds>, got {line!r}')
        out.append((rid.strip(), float(duration)))
    return out


def run_meetings(
    meetings: list[tuple[str, float]],
    *,
    out: Path,
    audio_path: Callable[[str], str],
    submit: Callable[[str], tuple[Any, float]],
    write_hyp: Callable[[str, Any], dict],
    policy: RetryPolicy,
    busy_type: type[BaseException],
    fail_types: tuple[type[Exception], ...],
    sleep: Callable[[float], None] = time.sleep,
    only: Collection[str] = (),
) -> dict[str, Any]:
    """Run the meetings one after another and return the run record (``run.json`` minus VRAM).

    A meeting that fails is recorded under ``_failed`` and the run goes on.
    """
    (out / 'hyp').mkdir(parents=True, exist_ok=True)
    rows: dict[str, Any] = {}
    for rid, duration in meetings:
        if only and rid not in only:
            continue
        got = submit_with_retries(submit, audio_path(rid), policy, busy_type, fail_types, sleep)
        rows.setdefault('_attempts', {})[rid] = got.attempts
        if got.error is not None:
            rows.setdefault('_failed', {})[rid] = repr(got.error)[:400]
            print(rid, 'FAILED', repr(got.error)[:200], flush=True)
            continue
        doc = write_hyp(rid, got.result)
        (out / 'hyp' / f'{rid}.json').write_text(json.dumps(doc, indent=1) + '\n')
        rows[rid] = {
            'duration_s': duration,
            'wall_s': got.wall_s,
            'stage_s': dict(got.result.stage_timings.seconds),
            'asr_model': got.result.provenance.asr_model,
        }
        print(rid, f'{got.wall_s:.1f}s', got.result.provenance.asr_model, flush=True)
    return rows


def count_words(hyp_dir: Path) -> tuple[int, int]:
    """(words, words timed) over every hypothesis in ``hyp_dir``.

    A word is timed when its start and end are numbers and the end is not before the start.
    """
    total = timed = 0
    for path in sorted(hyp_dir.glob('*.json')):
        for word in json.loads(path.read_text())['words']:
            total += 1
            start, end = word.get('start'), word.get('end')
            timed += int(
                isinstance(start, int | float) and isinstance(end, int | float) and end >= start
            )
    return total, timed


def score_command(
    run_dir: Path, refs: Path, recordings: list[str], python: str = sys.executable
) -> list[str]:
    """The scorer call: repo WER plus ``wer_whisper``; a subset writes ``asr-sub.json``."""
    out = run_dir / ('asr-sub.json' if recordings else 'asr.json')
    cmd = [
        python,
        str(HERE / 'score_asr_parity.py'),
        '--hyp',
        str(run_dir / 'hyp'),
        '--ref',
        str(refs),
        '--normalizer',
        'whisper',
        '--out',
        str(out),
    ]
    return cmd + ['--recordings', ','.join(recordings)] if recordings else cmd


def summarise(
    name: str, run: dict[str, Any], score_doc: dict[str, Any], words: tuple[int, int]
) -> dict[str, Any]:
    """One summary record from a run record, the scorer's output and the word counts."""
    aggregate = score_doc['aggregate']
    files = {k: v for k, v in run.items() if not k.startswith('_')}
    audio = sum(v['duration_s'] for v in files.values())
    wall = sum(v['wall_s'] for v in files.values())

    def metric(key: str) -> float | None:
        return cast(float | None, aggregate.get(key, {}).get('value'))

    return {
        'run': name,
        'n_files': len(files),
        'failed': run.get('_failed', {}),
        'wer': metric('wer'),
        'wer_whisper': metric('wer_whisper'),
        'within100': metric('pct_start_within_100ms'),
        'within200': metric('pct_start_within_200ms'),
        'timed_cov_matched': metric('word_start_timed_coverage'),
        'hyp_words': words[0],
        'hyp_words_timed': words[1],
        'rtfx_total': round(audio / wall, 1) if wall else None,
        'asr_s': round(sum(v['stage_s'].get('asr', 0) for v in files.values()), 1),
        'busy_retries': sum(v - 1 for v in run.get('_attempts', {}).values()),
        'peak_vram_mib': run['_peak_vram_mib'],
        'model': sorted({v['asr_model'] for v in files.values()}),
    }


def _models(arg: str) -> list[str]:
    return [m.strip() for m in arg.split(',') if m.strip()]


def cmd_run(a: argparse.Namespace) -> int:
    """Run every model's pass against the engine and write each run record."""
    sys.path.insert(0, str(HERE / 'wn_oracle'))
    import engine_baseline3 as eb

    eb._app()
    from export_hypotheses import _words

    from app.engine_client.client import EngineClient
    from app.engine_client.errors import EngineBusyError, EngineError

    eb.SNAPSHOT.update({**SNAPSHOT_OVERRIDES, 'source_language': a.language})
    secret = a.secret_file.read_text().strip()

    def auth_headers() -> dict[str, str]:
        return {'authorization': f'Bearer {secret}'}

    client = EngineClient(a.grpc, headers=auth_headers)
    features = client.capacity()
    meetings = parse_meetings(a.list.read_text())
    policy = RetryPolicy(a.busy_attempts, a.busy_default_s, a.busy_cap_s)
    failed = False
    for model in a.models:
        ask = make_ask(model, a.family)
        out = a.out / run_name(model)
        vram = eb.VramPeak(a.gpu, a.engine_pid) if a.engine_pid else None
        if vram:
            vram.start()

        def submit(path: str, ask: Any = ask) -> tuple[Any, float]:
            return cast(tuple[Any, float], eb._submit(client, features, path, ask, ()))

        def write_hyp(rid: str, result: Any, label: str = out.name) -> dict[str, Any]:
            return cast(
                dict[str, Any],
                eb._doc(rid, result, _words(eb._assigned(result, rid)), [], {'run': label}),
            )

        rows = run_meetings(
            meetings,
            out=out,
            audio_path=lambda rid: str(a.audio_root / f'{rid}{a.audio_suffix}'),
            submit=submit,
            write_hyp=write_hyp,
            policy=policy,
            busy_type=EngineBusyError,
            fail_types=(EngineError, OSError),
            only=frozenset(a.only),
        )
        rows['_peak_vram_mib'] = vram.stop() if vram else 0
        rows['_ts'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
        (out / 'run.json').write_text(json.dumps(rows, indent=1) + '\n')
        failed = failed or bool(rows.get('_failed'))
    return 1 if failed else 0


def cmd_score(a: argparse.Namespace) -> int:
    """Score each model's finished run and print one JSON summary line per run."""
    status = 0
    for model in a.models:
        run_dir = a.out / run_name(model)
        if not (run_dir / 'run.json').is_file():
            print(f'{run_dir}: no run.json', file=sys.stderr)
            status = 1
            continue
        cmd = score_command(run_dir, a.refs, a.recordings)
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, timeout=3600)
        score_doc = json.loads(Path(cmd[cmd.index('--out') + 1]).read_text())
        run = json.loads((run_dir / 'run.json').read_text())
        print(json.dumps(summarise(run_dir.name, run, score_doc, count_words(run_dir / 'hyp'))))
    return status


def build_parser() -> argparse.ArgumentParser:
    """The ``run`` and ``score`` command lines."""
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0], epilog=None)
    sub = ap.add_subparsers(dest='command', required=True)
    run = sub.add_parser('run', help='send every meeting to the engine, once per model')
    env = os.environ.get
    run.add_argument('--grpc', default=env('OT_ENGINE_GRPC'), required=not env('OT_ENGINE_GRPC'))
    run.add_argument(
        '--secret-file',
        type=Path,
        default=env('OT_ENGINE_SECRET_FILE'),
        required=not env('OT_ENGINE_SECRET_FILE'),
        help='file holding the engine bearer secret',
    )
    run.add_argument(
        '--audio-root',
        type=Path,
        default=env('OT_ASR_AUDIO_ROOT'),
        required=not env('OT_ASR_AUDIO_ROOT'),
        help='directory the engine can read the meetings from (its own path)',
    )
    run.add_argument('--audio-suffix', default='.Mix-Headset.wav')
    run.add_argument(
        '--list',
        type=Path,
        default=env('OT_ASR_LIST'),
        required=not env('OT_ASR_LIST'),
        help='<id><TAB><duration seconds> per line',
    )
    run.add_argument('--models', type=_models, required=True, help='comma list; slot = default')
    run.add_argument('--out', type=Path, required=True)
    run.add_argument('--only', type=_models, default=[], help='comma list of recording ids')
    run.add_argument('--language', default='en')
    run.add_argument(
        '--family',
        choices=('whisper', 'parakeet', 'auto'),
        default='whisper',
        help='ASR family each job asks for (parakeet: use --models slot)',
    )
    run.add_argument('--engine-pid', type=int, help='engine process id: enables the VRAM peak')
    run.add_argument('--gpu', type=int, default=1, help='nvidia-smi index of the engine card')
    run.add_argument('--busy-attempts', type=int, default=RetryPolicy.attempts)
    run.add_argument('--busy-default-s', type=float, default=RetryPolicy.default_pause_s)
    run.add_argument('--busy-cap-s', type=float, default=RetryPolicy.cap_s)
    run.set_defaults(func=cmd_run)
    score = sub.add_parser('score', help='WER, timing, RTF and VRAM of finished runs')
    score.add_argument(
        '--refs',
        type=Path,
        default=env('OT_ASR_REFS'),
        required=not env('OT_ASR_REFS'),
        help='directory of ot-parity-ref/v1 references',
    )
    score.add_argument('--out', type=Path, required=True)
    score.add_argument('--models', type=_models, required=True)
    score.add_argument('--recordings', type=_models, default=[], help='score only these ids')
    score.set_defaults(func=cmd_score)
    return ap


def main(argv: list[str] | None = None) -> int:
    """Entry point."""
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == '__main__':
    raise SystemExit(main())
