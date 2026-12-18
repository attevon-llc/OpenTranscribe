"""The engine's own load tools as window sessions: live latency, stepped live load, playback.

Each session is the same skeleton as a timing session (worktree, preflight, fresh stack, teardown) around
one tool of the repo, run unchanged:

* ``L-live``     ``ot-live-sim run`` over AMI meetings, then ``scripts/bench/score_live_latency.py``;
* ``L-load``     ``ot-engine-bench load run`` over scaled copies of ``docs/results/benchmark-corpus/load_mix_g5.json``
                 (a batch background plus live sessions), one report per step;
* ``L-playback`` ``playback_matrix.py`` builds the long video, ``scripts/bench/playback-load-test.py`` plays
                 viewers beside a transcription.

The engine's gRPC and WebSocket ports are not published, so the tools reach the container by its address
on the compose network. Live tokens are signed locally with the stack's own live key (``--mint local``):
the API route would need a CSRF header the Rust tools cannot send (``backend/app/middleware/csrf.py``
demands ``X-CSRF-Token`` for any request carrying the access cookie). The result of a session is the
tool's own report plus an ``ot-paper-aux/v1`` record with the identity, the preflight verdict and the
digests (``aux_record.py``).
"""

from __future__ import annotations

import copy
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from paper_bench import plan, run, schedule
from paper_bench.steps import Context, Step
from paper_bench.systems import CORPUS_DIR, NAS_ROOT, REPO
from paper_bench.tool_session import (
    ENGINE_GRPC_PORT,
    ToolPlan,
    Where,
    mint_flags,
    run_tool_session,
    stack_files,
)

LIVE_MANIFEST = 'parity_ami_test16.json'
LIVE_ENGINES = 'nvidia_streaming,parakeet,whisper'
LIVE_SESSIONS = 12
LIVE_STAGGER_S = 20
LIVE_MAX_SECONDS = 300
LOAD_MIX = CORPUS_DIR / 'load_mix_g5.json'
#: Fractions of the mix's live sessions, one report each: the load steps of figure F3-6.
LOAD_STEPS = (0.25, 0.5, 1.0)
LOAD_SECONDS = 300
LOAD_GRACE_S = 120
#: ``engine.playback.max_sessions`` default (engine/config/defaults.toml); the test must be told it.
PLAYBACK_SESSIONS = 2
PLAYBACK_TRANSCRIBE = NAS_ROOT / 'ami' / 'audio' / 'ES2004a.Mix-Headset.wav'
PLAYBACK_VIDEO_ROW = 'load_long.avi'


def scaled_mix(
    base: dict[str, Any], factor: float, corpus_dir: Path = CORPUS_DIR
) -> dict[str, Any]:
    """A copy of a load mix with ``factor`` times the live sessions (at least 1) and absolute manifests."""
    mix = copy.deepcopy(base)
    mix['name'] = f'{base["name"]}-x{factor:g}'
    for corpus in mix.get('batch', {}).get('corpora', []):
        corpus['manifest'] = str(corpus_dir / corpus['manifest'])
    for entry in mix.get('live', []):
        entry['sessions'] = max(1, round(entry['sessions'] * factor))
        entry['corpus']['manifest'] = str(corpus_dir / entry['corpus']['manifest'])
    return mix


def _write_mix(path: Path, factor: float) -> Step:
    def write(_: Context) -> None:
        mix = scaled_mix(json.loads(LOAD_MIX.read_text(encoding='utf-8')), factor)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(mix, indent=2) + '\n', encoding='utf-8')

    return Step(f'write-mix-{path.stem}', call=write)


def live_plan(where: Where) -> ToolPlan:
    """F3-5: first-word latency of simulated live streams, scored by ``score_live_latency.py``."""
    _, key = stack_files(where.worktree, where.spec)
    run_log, report = where.raw / 'live-run.jsonl', where.raw / 'live-latency.json'
    return ToolPlan(
        binaries=('ot-live-sim',),
        engine_address=True,
        steps=[
            Step(
                'live-sim',
                (
                    str(where.bin_dir / 'ot-live-sim'),
                    'run',
                    '--corpus',
                    str(CORPUS_DIR / LIVE_MANIFEST),
                    '--audio-root',
                    str(NAS_ROOT),
                    '--seed',
                    '1',
                    '--sessions',
                    str(LIVE_SESSIONS),
                    '--stagger-s',
                    str(LIVE_STAGGER_S),
                    '--engines',
                    LIVE_ENGINES,
                    *mint_flags(key),
                    '--max-seconds',
                    str(LIVE_MAX_SECONDS),
                    '--out',
                    str(run_log),
                ),
                timeout_s=LIVE_SESSIONS * LIVE_STAGGER_S + LIVE_MAX_SECONDS + 600,
                sampled=True,
            ),
            Step(
                'score-live-latency',
                (
                    sys.executable,
                    str(REPO / 'scripts' / 'bench' / 'score_live_latency.py'),
                    '--run',
                    str(run_log),
                    '--out',
                    str(report),
                ),
                timeout_s=600,
            ),
        ],
        outputs=[('live-run', run_log, False), ('live-latency', report, True)],
    )


def load_plan(where: Where) -> ToolPlan:
    """F3-6: the g5 mix at a quarter, a half and all of its live sessions, a batch job beside them."""
    secret, key = stack_files(where.worktree, where.spec)
    result = ToolPlan(binaries=('ot-engine-bench',), engine_address=True)
    for factor in LOAD_STEPS:
        tag = f'x{factor:g}'
        mix, report = where.raw / f'mix-{tag}.json', where.raw / f'load-{tag}.json'
        result.steps += [
            _write_mix(mix, factor),
            Step(
                f'load-{tag}',
                (
                    str(where.bin_dir / 'ot-engine-bench'),
                    'load',
                    'run',
                    '--mix',
                    str(mix),
                    '--seconds',
                    str(LOAD_SECONDS),
                    '--grace-s',
                    str(LOAD_GRACE_S),
                    '--grpc',
                    f'{{engine_ip}}:{ENGINE_GRPC_PORT}',
                    '--secret-file',
                    str(secret),
                    *mint_flags(key),
                    '--out',
                    str(report),
                ),
                timeout_s=LOAD_SECONDS + LOAD_GRACE_S + 900,
                sampled=True,
                ok_codes=(0, 1),
            ),
        ]
        result.outputs.append((f'load-{tag}', report, True))
    return result


def playback_plan(where: Where) -> ToolPlan:
    """F3-7: HLS viewers beside one transcription; exit 1 (a gate failed) is a result, not an error."""
    media, report = where.raw / 'media', where.raw / 'playback.json'
    spec = where.spec
    video = media / PLAYBACK_VIDEO_ROW
    return ToolPlan(
        engine_address=True,
        steps=[
            Step(
                'playback-video',
                (
                    sys.executable,
                    str(REPO / 'backend' / 'tests' / 'fixtures' / 'playback_matrix.py'),
                    '--out',
                    str(media),
                    '--rows',
                    PLAYBACK_VIDEO_ROW,
                ),
                timeout_s=1800,
            ),
            Step(
                'playback-load',
                (
                    sys.executable,
                    str(REPO / 'scripts' / 'bench' / 'playback-load-test.py'),
                    '--sessions',
                    str(PLAYBACK_SESSIONS),
                    '--max-sessions',
                    str(PLAYBACK_SESSIONS),
                    '--video',
                    str(video),
                    '--transcribe-file',
                    str(PLAYBACK_TRANSCRIBE),
                    '--json',
                    str(report),
                    '--base-url',
                    '{api_url}',
                ),
                env=plan.stack_env(spec),
                timeout_s=7200,
                sampled=True,
                ok_codes=(0, 1),
            ),
        ],
        outputs=[('playback', report, True)],
    )


BUILDERS: dict[str, Callable[[Where], ToolPlan]] = {
    'L-live': live_plan,
    'L-load': load_plan,
    'L-playback': playback_plan,
}


def tool_session(
    window: str,
    session: schedule.Session,
    opts: run.Options,
    out: Callable[[str], None] = print,
) -> int:
    """One tool leg: stack up, the tool, its scorer, the aux record, stack down."""
    return int(run_tool_session(window, session, opts, out, BUILDERS))
