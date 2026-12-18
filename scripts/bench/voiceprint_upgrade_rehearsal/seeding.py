"""`seed-copy`, `seed-corpus`, `upgrade`, `make-v3`: building the rehearsal's starting states.

Nothing here writes to the live stack. `seed-copy` reads live through pg_dump (`opentr.sh
backup`), MinIO listing and mirror, and OpenSearch scroll, and proves it by recording the live
`_cat/indices` doc counts and MinIO object count before and after.

Deviation from plan 8.2 (reported by the lane): the speakers* copy is a read-only scroll plus
bulk into the fresh cluster, not an OpenSearch snapshot. A snapshot needs a repository registered
on the LIVE cluster and a `path.repo` both clusters reach; neither holds for an isolated fresh
stack, and registering a repository is a write to live.

`make-v3` writes a SYNTHETIC unit vector per speaker, profile and cluster document. That is
legitimate because the migration reads which documents exist (plan P1/P2), never legacy vector
values.
"""

from __future__ import annotations

import csv
import json
import math
import random
import shutil
from pathlib import Path
from typing import Any

from .runner import Runner
from .stack import Stack

LIVE_PREFIX = 'opentranscribe'
LIVE_MINIO_PORT = 5178
CORPUS_MANIFEST = Path('/mnt/nas/datasets/speech/MANIFEST.tsv')
V3_DIM = 512
_SYSTEM_SETTINGS = {'uuid', 'creation_date', 'provided_name', 'version'}


class _SeededRandom(random.Random):
    """Reproducible sampling for fixtures and benchmarks (not security-sensitive)."""


def tag_worktree(rn: Runner, tag: str) -> Path:
    """Return the worktree path used for a version tag."""
    return rn.repo / '.claude' / 'worktrees' / f'rehearsal-{tag}'


def start_old_version(rn: Runner, stack: Stack, tag: str, *, port_offset: int, gpu: int) -> None:
    """Start the fresh stack from a git worktree of `tag`, pulling that tag's published images."""
    wt = tag_worktree(rn, tag)
    if not wt.exists():
        rn.run(['git', 'worktree', 'add', '--detach', str(wt), tag])
    rn.run(
        [
            './opentr.sh',
            'start',
            'prod',
            '--fresh',
            stack.name,
            '--port-offset',
            str(port_offset),
            '--gpu-device',
            str(gpu),
            '--no-bindmount',
        ],
        cwd=wt,
        env={'OT_IMAGE_TAG': tag},
    )


def _live_state(rn: Runner, minio_env: dict[str, str], bucket: str) -> dict[str, Any]:
    rows = rn.run(
        [
            'docker',
            'exec',
            f'{LIVE_PREFIX}-opensearch',
            'curl',
            '-sS',
            'http://localhost:9200/_cat/indices?format=json&h=index,docs.count',
        ],
        capture=True,
    )
    listing = rn.run(['mc', 'ls', '--recursive', f'live/{bucket}'], env=minio_env, capture=True)
    indices = {r['index']: r['docs.count'] for r in json.loads(rows)} if rows.strip() else {}
    return {'indices': indices, 'minio_objects': len(listing.splitlines())}


def _minio_env(rn: Runner, container: str, port: int, alias: str) -> dict[str, str]:
    if rn.dry_run:
        return {f'MC_HOST_{alias}': f'http://<user>:<password>@localhost:{port}'}
    user = rn.run(
        ['docker', 'exec', container, 'printenv', 'MINIO_ROOT_USER'], capture=True
    ).strip()
    pwd = rn.run(
        ['docker', 'exec', container, 'printenv', 'MINIO_ROOT_PASSWORD'], capture=True
    ).strip()
    if not user or not pwd:
        raise SystemExit(f'{container} exposes no MINIO_ROOT_USER/MINIO_ROOT_PASSWORD')
    return {f'MC_HOST_{alias}': f'http://{user}:{pwd}@localhost:{port}'}


def _newest_backup(rn: Runner) -> str:
    if rn.dry_run:
        return '<newest file written by `./opentr.sh backup` under backups/>'
    files = sorted((rn.repo / 'backups').glob('*'), key=lambda f: f.stat().st_mtime)
    if not files:
        raise SystemExit('no file under backups/ after `./opentr.sh backup`')
    return str(files[-1])


def _copy_index(rn: Runner, src: Stack | None, dst: Stack, index: str) -> None:
    """Recreate `index` (mapping, settings) in dst and copy its documents. Source is only read."""
    src_container = f'{LIVE_PREFIX}-opensearch' if src is None else src.container('opensearch')
    probe = dst  # opensearch() addresses by container, so either Stack works for the call
    meta = probe.opensearch(rn, index, container=src_container).get(index, {})
    settings = {
        k: v
        for k, v in meta.get('settings', {}).get('index', {}).items()
        if k not in _SYSTEM_SETTINGS
    }
    dst.opensearch(rn, index, method='DELETE')
    dst.opensearch(
        rn,
        index,
        method='PUT',
        data=json.dumps({'settings': {'index': settings}, 'mappings': meta.get('mappings', {})}),
    )
    hits = probe.scroll(rn, index, container=src_container)
    dst.bulk_index(rn, index, [(h['_id'], h['_source']) for h in hits])


def seed_copy(rn: Runner, stack: Stack, args: Any) -> int:
    """Copy the live library into the fresh stack, leaving live untouched."""
    if not args.from_live:
        raise SystemExit('seed-copy only supports --from-live')
    if not rn.dry_run and shutil.which('mc') is None:
        raise SystemExit('the MinIO client `mc` is required on the host')
    live = _minio_env(rn, f'{LIVE_PREFIX}-minio', LIVE_MINIO_PORT, 'live')
    fresh = _minio_env(rn, stack.container('minio'), LIVE_MINIO_PORT + args.port_offset, 'fresh')
    before = _live_state(rn, live, args.bucket)
    rn.run(['./opentr.sh', 'backup'])
    dump = args.backup_file or _newest_backup(rn)
    start_old_version(
        rn, stack, args.from_version, port_offset=args.port_offset, gpu=args.gpu_device
    )
    # .fresh/<name> state lives in the checkout that started the stack: the tag worktree, until `upgrade`
    rn.run(
        ['./opentr.sh', 'restore', '--fresh', stack.name, '--yes', '--no-restart', dump],
        cwd=tag_worktree(rn, args.from_version),
    )
    rn.run(
        ['mc', 'mirror', '--overwrite=false', f'live/{args.bucket}', f'fresh/{args.bucket}'],
        env={**live, **fresh},
    )
    names = rn.run(
        [
            'docker',
            'exec',
            f'{LIVE_PREFIX}-opensearch',
            'curl',
            '-sS',
            'http://localhost:9200/_cat/indices/speakers*?h=index',
        ],
        capture=True,
    ).split()
    for index in names:
        _copy_index(rn, None, stack, index)
    alias = stack.opensearch(rn, '_alias/speakers', container=f'{LIVE_PREFIX}-opensearch')
    actions = [{'add': {'index': i, 'alias': 'speakers'}} for i in sorted(alias)]
    stack.opensearch(rn, '_aliases', method='POST', data=json.dumps({'actions': actions}))
    after = _live_state(rn, live, args.bucket)
    if not rn.dry_run and before != after:
        print(f'SOURCE CHANGED during the copy:\n before={before}\n after={after}', flush=True)
        return 1
    if not rn.dry_run:
        rn.note(
            'live _cat/indices doc counts and MinIO object count are identical before and after'
        )
    return 0


def pick_meetings(manifest: Path, hours: float) -> list[dict[str, str]]:
    """Meetings in manifest order (ami then icsi interleaved by row) until `hours` is reached."""
    with manifest.open(newline='') as fh:
        rows = [r for r in csv.DictReader(fh, delimiter='\t') if r['dataset'] in ('ami', 'icsi')]
    by_set: dict[str, list[dict[str, str]]] = {'ami': [], 'icsi': []}
    for r in rows:
        by_set[r['dataset']].append(r)
    ordered = [r for pair in zip(by_set['ami'], by_set['icsi'], strict=False) for r in pair]
    ordered += by_set['ami'][len(by_set['icsi']) :] + by_set['icsi'][len(by_set['ami']) :]
    chosen, total = [], 0.0
    for r in ordered:
        if total >= hours * 3600:
            break
        chosen.append(r)
        total += float(r['duration_s'])
    return chosen


def human_subset(speaker_uuids: list[str], every: int = 3) -> list[str]:
    """Deterministic: every third speaker by sorted uuid gets a human name."""
    return sorted(speaker_uuids)[::every]


def seed_corpus(rn: Runner, stack: Stack, args: Any) -> int:
    """Seed the old-version stack with a corpus of AMI and ICSI meetings."""
    start_old_version(
        rn, stack, args.from_version, port_offset=args.port_offset, gpu=args.gpu_device
    )
    meetings = pick_meetings(CORPUS_MANIFEST, args.hours) if CORPUS_MANIFEST.is_file() else []
    if not meetings and not rn.dry_run:
        raise SystemExit(f'{CORPUS_MANIFEST} is missing or empty')
    rn.note(
        f'{len(meetings)} meetings (AMI+ICSI, CC BY 4.0) to reach {args.hours} h; each upload waits '
        f'at most {args.wait_s} s'
    )
    if rn.dry_run:
        rn.note(
            'per meeting: POST /api/files via e2e_bench.upload_file_via_api, then poll to completed'
        )
    else:
        from e2e_bench.backend_api import poll_task_completion, upload_file_via_api

        token = stack.token()
        for m in meetings:
            _, body, _ = upload_file_via_api(
                stack.api_url(), token, str(CORPUS_MANIFEST.parent / m['audio_path'])
            )
            if not poll_task_completion(stack.api_url(), body['uuid'], token, timeout=args.wait_s):
                raise SystemExit(f'{m["meeting_id"]} did not complete within {args.wait_s} s')
    uuids = stack.psql(rn, "SELECT string_agg(uuid::text, ',') FROM speaker").split(',')
    for uuid in human_subset([u for u in uuids if u]):
        stack.api(rn, 'PUT', f'/api/speakers/{uuid}', {'display_name': f'Rehearsal {uuid[:8]}'})
    return 0


def upgrade(rn: Runner, stack: Stack, args: Any) -> int:
    """Move the seeded stack onto the v0.8.0 images already built (`pull_policy: never`; no --build)."""
    rn.run(
        [
            './opentr.sh',
            'start',
            'dev',
            '--fresh',
            stack.name,
            '--port-offset',
            str(args.port_offset),
            '--gpu-device',
            str(args.gpu_device),
            '--no-bindmount',
        ]
    )
    return 0


def synthetic_vector(seed: str, dim: int = V3_DIM) -> list[float]:
    """Return a reproducible unit-length random vector for ``seed``."""
    rng = _SeededRandom(seed)
    vec = [rng.gauss(0.0, 1.0) for _ in range(dim)]
    norm = math.sqrt(sum(x * x for x in vec))
    return [x / norm for x in vec]


def make_v3(rn: Runner, stack: Stack, args: Any) -> int:
    """Rebuild the speaker index with the old 3-dimension embedding layout."""
    meta = stack.opensearch(rn, 'speakers_v4').get('speakers_v4', {})
    settings = {
        k: v
        for k, v in meta.get('settings', {}).get('index', {}).items()
        if k not in _SYSTEM_SETTINGS
    }
    mappings = json.loads(json.dumps(meta.get('mappings', {})))
    mappings.get('properties', {}).get('embedding', {})['dimension'] = V3_DIM
    stack.opensearch(
        rn,
        'speakers_v3',
        method='PUT',
        data=json.dumps({'settings': {'index': settings}, 'mappings': mappings}),
    )
    docs = []
    for hit in stack.scroll(rn, 'speakers_v4'):
        src = dict(hit['_source'])
        if 'embedding' in src:
            src['embedding'] = synthetic_vector(f'{args.seed}:{hit["_id"]}')
        docs.append((hit['_id'], src))
    stack.bulk_index(rn, 'speakers_v3', docs)
    # one atomic request: the alias never points at nothing
    stack.opensearch(
        rn,
        '_aliases',
        method='POST',
        data=json.dumps(
            {
                'actions': [
                    {'remove': {'index': 'speakers_v4', 'alias': 'speakers'}},
                    {'add': {'index': 'speakers_v3', 'alias': 'speakers'}},
                ]
            }
        ),
    )
    stack.opensearch(rn, 'speakers_v4', method='DELETE')
    return 0
