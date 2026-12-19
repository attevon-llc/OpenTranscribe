#!/usr/bin/env python3
r"""Probes of a running ot-engine: cancel latency, reattach, host memory per job, shadow diff.

``cancel``, ``reattach`` and ``shadow-assembly`` talk gRPC to the engine, whose port is never
published, so they run inside the backend container (it has the generated stubs and the
engine's secret file mounted), with this file piped in as the other probes of this repo are::

    ID=$(python3 scripts/bench/bench_identity.py --gpu 1)          # on the host
    docker exec -i "$BACKEND" python3 - cancel --s3 BUCKET/KEY --family whisper \
        --identity-json "$ID" --system v080-w2-cancel < scripts/engine/engine_probes.py > cancel.json

``rss`` runs on the host (it reads ``/proc`` of the engine's container) while a job runs::

    python3 scripts/engine/engine_probes.py rss --container "$ENGINE" --duration 1800 --identity-json "$ID" \
        --system v080-w2-rss --out rss.json

What each measures (all write an ``ot-parity-score/v1`` file that ``scripts/bench/parity_gate.py`` reads):

* ``cancel``: seconds from sending ``JobsService.Cancel`` for a running job to the ``cancelled`` event on
  its stream (``latency_s``; gate ``cancel.latency_s_max`` = 2 s).
* ``reattach``: drop a running job's stream, submit the same ``job_id`` again, and require
  ``Accepted.reattached`` (``ok`` = 1 or 0; gate ``reattach.ok_min``).
* ``rss``: engine anonymous memory (``RssAnon``) above its idle baseline plus the decoder child's
  RSS, at the worst sample, per in-flight job (``per_job_mb``; gate ``rss.per_job_mb_max`` = 300;
  the spool mapping is file-backed and reclaimable, so ``VmRSS`` of the engine would overstate it).
* ``shadow-assembly``: a job with ``assembly.mode = assigned`` compared with a stored transcript
  (an ``ot-parity-hyp/v1`` file from ``export_hypotheses.py``): word match, speaker agreement under
  the best one-to-one label mapping, median start difference. Evidence for moving speaker
  assignment into the engine, not a gate.

Every output carries the commit and the card (``--identity-json``, from ``bench_identity.py``).
Exit 0 on success, 2 on bad input or a probe that could not run.
"""

from __future__ import annotations

import argparse
import collections
import difflib
import json
import os
import re
import statistics
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

SCORE_SCHEMA = 'ot-parity-score/v1'
DECIMALS = 6
_DEFAULT_GRPC_PORT = '8711'  # server.grpc_bind; not published
_MAX_RESULT_BYTES = 256 * 1024 * 1024
_MAX_DEADLINE_S = 6 * 3600  # every wait is bounded
FAMILIES = ('auto', 'parakeet', 'whisper')


class ProbeError(Exception):
    """The probe could not run or its precondition did not hold: exit code 2."""


def _metric(value: float | None, n: int = 1) -> dict[str, Any]:
    return {'value': None if value is None else round(value, DECIMALS) + 0.0, 'n': n}


def score_text(probe: str, system: str, aggregate: dict, identity: dict, extra: dict) -> str:
    """Render a probe result as the score document text.

    Args:
        probe: Probe name.
        system: System under test.
        aggregate: Aggregate metrics.
        identity: Engine and model identity block.
        extra: Extra fields merged into the document.
    """
    doc = {
        'schema': SCORE_SCHEMA,
        'kind': 'probe',
        'probe': probe,
        'system': system,
        'n_recordings': 0,
        'aggregate': aggregate,
        'run': identity,
        'recordings': {},
        'regions': {},
        **extra,
    }
    return json.dumps(doc, sort_keys=True, indent=2, ensure_ascii=False) + '\n'


def parse_identity(text: str, cpu_only: bool = False) -> dict[str, Any]:
    """The ``bench_identity.py`` block; a number without a commit and a card is refused."""
    try:
        ident = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ProbeError(f'--identity-json is not JSON: {exc}') from exc
    gpu = ident.get('gpu') if isinstance(ident, dict) else None
    if not isinstance(ident, dict) or not ident.get('commit'):
        raise ProbeError(
            '--identity-json has no commit (python3 scripts/bench/bench_identity.py --gpu N)'
        )
    if not cpu_only and not (isinstance(gpu, dict) and gpu.get('name') and gpu.get('pci_bus_id')):
        raise ProbeError('--identity-json names no GPU name and PCI bus id (or pass --cpu-only)')
    return ident


# ---------------------------------------------------------------------------------------------
# gRPC probes (run in the backend container)
# ---------------------------------------------------------------------------------------------
def _kind(event: Any) -> str | None:
    kind: str | None = event.WhichOneof('kind')
    return kind


def _events(call: Any) -> Any:
    """The ``JobEvent`` inside each ``SubmitResponse`` of a stream."""
    for response in call:
        yield response.event


def _wait_running(call: Any) -> None:
    """Consume ``call`` until the first progress event, i.e. the job is past admission."""
    for event in _events(call):
        kind = _kind(event)
        if kind == 'progress':
            return
        if kind in ('result', 'result_chunk', 'error', 'cancelled'):
            raise ProbeError(
                f'the job ended ({kind}) before the probe could act; use a longer file'
            )
    raise ProbeError('the stream closed before the job reported progress')


def probe_cancel(
    jobs: Any,
    pb: Any,
    request: Any,
    metadata: list,
    deadline_s: float,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, float]:  # fmt: skip -- hand-aligned layout kept for readability
    """Seconds from ``Cancel`` to the ``cancelled`` event of a running job."""
    call = jobs.Submit(request, metadata=metadata, timeout=deadline_s)
    _wait_running(call)
    start = clock()
    reply = jobs.Cancel(pb.CancelRequest(job_id=request.job_id), metadata=metadata, timeout=10)
    if not reply.found:
        raise ProbeError('Cancel said the engine does not know the running job')
    for event in _events(call):
        kind = _kind(event)
        if kind == 'cancelled':
            return {'latency_s': clock() - start}
        if kind in ('result', 'error') or (kind == 'result_chunk' and event.result_chunk.last):
            raise ProbeError(f'the job ended with {kind} instead of cancelled')
    raise ProbeError('the stream closed without a cancelled event')


def probe_reattach(
    jobs: Any,
    pb: Any,
    request: Any,
    metadata: list,
    deadline_s: float,
    hold_s: float,
    run_to_end: bool,
) -> dict[str, float]:  # fmt: skip -- hand-aligned layout kept for readability
    """Drop a running job's stream, submit the same ``job_id`` again, and read ``reattached``."""
    first = jobs.Submit(request, metadata=metadata, timeout=deadline_s)
    _wait_running(first)
    first.cancel()  # the client goes away; the job keeps running (engine.proto, Submit)
    time.sleep(hold_s)
    second = jobs.Submit(request, metadata=metadata, timeout=deadline_s)
    head = next(_events(second), None)
    if head is None or _kind(head) != 'accepted':
        raise ProbeError('the second Submit did not start with an accepted event')
    reattached = head.accepted.reattached
    if not run_to_end:
        jobs.Cancel(pb.CancelRequest(job_id=request.job_id), metadata=metadata, timeout=10)
    for event in _events(second):  # drain to the terminal event so the engine holds nothing for us
        if _kind(event) in ('result', 'error', 'cancelled'):
            break
    return {'ok': 1.0 if reattached else 0.0}


def collect_result(call: Any, assembler_cls: Any) -> Any:
    """The ``JobResult`` of a stream, whole or reassembled from chunks."""
    assembler = assembler_cls(_MAX_RESULT_BYTES)
    for event in _events(call):
        kind = _kind(event)
        if kind == 'result':
            return event.result
        if kind == 'result_chunk':
            done = assembler.feed(event.result_chunk)
            if done is not None:
                return done
        elif kind == 'error':
            raise ProbeError(f'the job failed: {event.error.code} {event.error.reason}')
        elif kind == 'cancelled':
            raise ProbeError('the job was cancelled')
    raise ProbeError('the stream closed without a result')


def _norm(word: str) -> str:
    return re.sub(r'[^\w]+', '', word.casefold())


def _best_mapping(pairs: list[tuple[str, str]]) -> dict[str, str]:
    """Greedy one-to-one engine-label -> stored-label mapping by descending co-occurrence."""
    counts = collections.Counter(pairs)
    mapping: dict[str, str] = {}
    used: set[str] = set()
    for (eng, stored), _ in counts.most_common():
        if eng not in mapping and stored not in used:
            mapping[eng] = stored
            used.add(stored)
    return mapping


def shadow_diff(engine_words: list[dict], stored_words: list[dict]) -> dict[str, dict]:
    """Engine-assigned words against stored words: text match, speaker agreement, start delta."""
    eng = [_norm(w['w']) for w in engine_words]
    old = [_norm(w['w']) for w in stored_words]
    blocks = difflib.SequenceMatcher(None, eng, old, autojunk=False).get_matching_blocks()
    matched = [(engine_words[i + k], stored_words[j + k]) for i, j, n in blocks for k in range(n)]
    total = len(eng) + len(old)
    mapping = _best_mapping([(e['speaker'], s['speaker']) for e, s in matched])
    agree = sum(1 for e, s in matched if mapping.get(e['speaker']) == s['speaker'])
    starts = [abs(e['start'] - s['start']) for e, s in matched if s.get('start') is not None]
    return {
        'shadow.word_text_match': _metric(2 * len(matched) / total if total else None, total),
        'shadow.speaker_agreement': _metric(
            agree / len(matched) if matched else None, len(matched)
        ),
        'shadow.word_start_median_abs_s': _metric(
            statistics.median(starts) if starts else None, len(starts)
        ),
        'shadow.engine_words': _metric(float(len(eng)), len(eng)),
        'shadow.stored_words': _metric(float(len(old)), len(old)),
    }


def engine_words(result: Any) -> list[dict]:
    """Flatten the assigned segments of an engine result into word dicts with start time and speaker."""
    return [
        {'w': w.word, 'start': w.start_s, 'speaker': w.speaker}
        for seg in result.assigned_segments
        for w in seg.words
    ]


def build_request(pb: Any, args: argparse.Namespace, assigned: bool) -> Any:
    """Build the engine job request for a probe from the CLI arguments.

    Args:
        pb: Generated protobuf module.
        args: Parsed arguments naming the S3 object or presigned URL, family and model.
        assigned: Whether to request speaker-assigned output.
    """
    source = pb.Source()
    if args.s3:
        bucket, _, key = args.s3.partition('/')
        source = pb.Source(s3=pb.S3Object(bucket=bucket, key=key))
    else:
        source = pb.Source(presigned_url=args.url)
    family = {
        'auto': pb.ASR_FAMILY_AUTO,
        'parakeet': pb.ASR_FAMILY_PARAKEET,
        'whisper': pb.ASR_FAMILY_WHISPER,
    }[args.family]  # fmt: skip -- hand-aligned layout kept for readability
    mode = pb.ASSEMBLY_MODE_ASSIGNED if assigned else pb.ASSEMBLY_MODE_RAW
    return pb.SubmitRequest(
        job_id=args.job_id or str(uuid.uuid4()),
        file_ref=f'probe-{uuid.uuid4()}',
        source=source,
        asr=pb.AsrOptions(
            family=family, model=args.model, word_timestamps=True, vad=pb.Vad(enabled=True)
        ),  # fmt: skip -- hand-aligned layout kept for readability
        diarization=pb.DiarizationOptions(enabled=True),
        assembly=pb.AssemblyOptions(mode=mode),
        priority=pb.PRIORITY_BULK,
        fairness_key=b'\x00' * 16,
        deadline_s=int(args.deadline_s),
        return_waveform=False,
    )


def _grpc_session(
    args: argparse.Namespace, assigned: bool
) -> tuple[ModuleType, Any, Any, list[tuple[str, str]], type[Any]]:
    """Stubs, request (stamped with the features it needs) and auth metadata; needs ``app``."""
    try:
        import grpc

        from app.engine_client import contract
        from app.engine_client._gen import engine_pb2 as pb
        from app.engine_client._gen import engine_pb2_grpc as pb_grpc
        from app.engine_client.admin_status import grpc_target
        from app.engine_client.http_auth import engine_auth_headers
        from app.engine_client.mapping import ResultAssembler
    except ImportError as exc:
        raise ProbeError(
            f'run this inside the backend container (cannot import {exc.name})'
        ) from exc
    target = args.target or grpc_target(os.environ.get('OT_ENGINE_URL', 'http://ot-engine:8710'))
    metadata = [(k.lower(), v) for k, v in engine_auth_headers().items()]
    channel = grpc.insecure_channel(target)
    capacity = pb_grpc.AdminServiceStub(channel).Capacity(
        pb.CapacityRequest(), timeout=10, metadata=metadata
    )  # fmt: skip -- hand-aligned layout kept for readability
    features = contract.check_capacity(capacity)
    request = build_request(pb, args, assigned)
    contract.stamp_required_features(request, features)
    return pb, pb_grpc.JobsServiceStub(channel), request, metadata, ResultAssembler


def run_grpc_probe(args: argparse.Namespace) -> str:
    """Run one gRPC probe against the engine and return its rendered score text."""
    identity = parse_identity(args.identity_json, args.cpu_only)
    pb, jobs, request, metadata, assembler = _grpc_session(args, args.probe == 'shadow-assembly')
    extra = {
        'job_id': request.job_id,
        'source': args.s3 or '(presigned url)',
        'family': args.family,
        'model': args.model,
    }  # fmt: skip -- hand-aligned layout kept for readability
    if args.probe == 'cancel':
        got = probe_cancel(jobs, pb, request, metadata, args.deadline_s)
        aggregate = {'latency_s': _metric(got['latency_s'])}
    elif args.probe == 'reattach':
        got = probe_reattach(
            jobs, pb, request, metadata, args.deadline_s, args.hold_s, args.run_to_end
        )  # fmt: skip -- hand-aligned layout kept for readability
        aggregate = {'ok': _metric(got['ok'])}
    else:
        stored = json.loads(Path(args.stored).read_text())
        result = collect_result(
            jobs.Submit(request, metadata=metadata, timeout=args.deadline_s), assembler
        )  # fmt: skip -- hand-aligned layout kept for readability
        aggregate = shadow_diff(engine_words(result), stored['words'])
        extra['stored'] = Path(args.stored).name
    return score_text(args.probe, args.system, aggregate, identity, extra)


# ---------------------------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------------------------
def _common(sub: argparse.ArgumentParser) -> None:
    sub.add_argument(
        '--identity-json', required=True, help='output of scripts/bench/bench_identity.py --gpu N'
    )  # fmt: skip -- hand-aligned layout kept for readability
    sub.add_argument('--cpu-only', action='store_true', help='the run used no GPU')
    sub.add_argument('--system', required=True)
    sub.add_argument('--out', type=Path, help='default: stdout')


def _grpc_args(sub: argparse.ArgumentParser) -> None:
    _common(sub)
    where = sub.add_mutually_exclusive_group(required=True)
    where.add_argument('--s3', help='BUCKET/KEY of the media (media_file.storage_path)')
    where.add_argument('--url', help='a presigned GET URL the engine may fetch')
    sub.add_argument('--family', choices=FAMILIES, default='whisper')
    sub.add_argument('--model', default='', help='model id inside the family (default: its own)')
    sub.add_argument('--job-id', default='', help='default: a fresh UUID')
    sub.add_argument('--target', default='', help='host:port of the gRPC listener (default: env)')
    sub.add_argument('--deadline-s', type=float, default=1800.0, help=f'at most {_MAX_DEADLINE_S}')


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser with one subcommand per probe."""
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='probe', required=True)
    _grpc_args(sub.add_parser('cancel', help='Cancel-to-cancelled latency of a running job'))
    re_ = sub.add_parser('reattach', help='resubmit a dropped job_id and require reattached')
    _grpc_args(re_)
    re_.add_argument('--hold-s', type=float, default=5.0, help='seconds between drop and resubmit')
    re_.add_argument(
        '--run-to-end', action='store_true', help='let the job finish (default: cancel)'
    )
    sh = sub.add_parser('shadow-assembly', help='engine-assigned segments against a stored hyp')
    _grpc_args(sh)
    sh.add_argument('--stored', required=True, help='ot-parity-hyp/v1 file of the same recording')
    rs = sub.add_parser('rss', help='memory per in-flight job from the engine container /proc')
    _common(rs)
    rs.add_argument('--container', required=True, help='the engine container name')
    rs.add_argument('--duration', type=float, required=True, help='seconds to sample, at most 4 h')
    rs.add_argument('--interval', type=float, default=2.0)
    rs.add_argument(
        '--inflight', type=int, default=1, help='jobs running at once during the window'
    )
    return ap


def _run_rss(args: argparse.Namespace) -> str:
    """The host-side probe; its module is a sibling file and is absent in the container."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import engine_probe_rss

    identity = parse_identity(args.identity_json, args.cpu_only)
    try:
        got, n = engine_probe_rss.run(args)
    except engine_probe_rss.RssProbeError as exc:
        raise ProbeError(str(exc)) from exc
    aggregate = {k: _metric(v, n) for k, v in got.items()}
    return score_text(
        'rss',
        args.system,
        aggregate,
        identity,
        {'container': args.container, 'inflight': args.inflight},
    )  # fmt: skip -- hand-aligned layout kept for readability


def main(argv: list[str] | None = None) -> int:
    """Run the selected probe and write its score document."""
    args = build_parser().parse_args(argv)
    try:
        if args.probe != 'rss' and not 0 < args.deadline_s <= _MAX_DEADLINE_S:
            raise ProbeError(f'--deadline-s must be in (0, {_MAX_DEADLINE_S}]')
        text = _run_rss(args) if args.probe == 'rss' else run_grpc_probe(args)
    except ProbeError as exc:
        print(f'engine_probes: {exc}', file=sys.stderr)
        return 2
    if args.out:
        args.out.write_text(text, encoding='utf-8')
    else:
        sys.stdout.write(text)
    return 0


if __name__ == '__main__':
    sys.exit(main())
