"""Cheap checks that turn a late, expensive discovery into a red in the first two minutes.

A prep or round run starts its stack legs only after the ``pre`` leg (``ot-pipeline preflight``)
passed; stage-1 legs never wait for it. Everything here is read-only and every check it makes is
repeated, in full, by the leg that owns it, so nothing is skipped by passing:

* ``generators``: the ``*-current`` generator hooks (``hooks.py`` names them from the pre-commit
  config), each on its own lock. ``queue-map-current`` failing as a 1.2 unit test at minute 12 was
  found this way before.
* ``collect``: ``pytest --collect-only`` of the unit, integration and e2e suites. A collection
  error (an import, a fixture, a marker) fails the run at minute 12 or later otherwise. The e2e
  suite refuses to start without a stack, so its URLs are a matching pair of closed local ports:
  collection never connects.
* ``gpu``: ``scripts/lib/gpu_slots.py check`` for the cards, shard count and lazy slots this leg
  was granted (``OT_TEST_SHARD_CARDS`` and ``OT_TEST_SHARD_KINDS``, the same grant the ``test`` leg
  gets): foreign GPU use that arrived since the run began shows here, not 33 minutes into the
  ``test`` leg.
* ``ports``: every host-port block the stack legs hold is free, and no two blocks overlap.
* ``images``: the third-party images of the base compose file and the test overlays are local (a
  missing one is pulled now, off the critical path).
"""

from __future__ import annotations

import collections
import concurrent.futures
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from . import hooks, model, prewarm

#: ``(argv, cwd, env)`` -> ``(exit code, output)``. Tests pass a fake.
Runner = Callable[[list[str], Path, Mapping[str, str]], tuple[int, str]]

#: Compose files whose literal ``image:`` references the stack legs pull.
IMAGE_FILES = (
    'docker-compose.yml',
    'deploy/compose/dev/docker-compose.ldap-test.yml',
    'deploy/compose/dev/docker-compose.mock-asr.yml',
)
_IMAGE = re.compile(r'^\s+image:\s+(\S+)')
#: Matching local ports (the backend is the frontend's + 1): no process listens on them.
_E2E_URLS = ('--base-url', 'http://127.0.0.1:59998', '--backend-url', 'http://127.0.0.1:59999')
_TAIL = 600
CHECK_TIMEOUT_S = 900


@dataclass(frozen=True)
class Outcome:
    """The verdict of one check; ``detail`` says what was checked, or why it failed."""

    name: str
    ok: bool
    detail: str


def run_process(argv: list[str], cwd: Path, env: Mapping[str, str]) -> tuple[int, str]:
    """One bounded subprocess; a missing binary or a timeout is exit 127 with the reason."""
    try:
        done = subprocess.run(
            argv,
            cwd=cwd,
            env=dict(env),
            capture_output=True,
            text=True,
            check=False,
            timeout=CHECK_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, f'{argv[0]}: {exc}'
    return done.returncode, (done.stdout + done.stderr).strip()


def _fail(name: str, lines: list[str]) -> Outcome:
    return Outcome(name, False, '; '.join(lines))


def _tail(output: str) -> str:
    return ' '.join(output[-_TAIL:].split())


def generators(repo: Path, env: Mapping[str, str], run: Runner) -> Outcome:
    """Every ``*-current`` hook passes (each on its own safe-precommit lock)."""
    found = [h for h in hooks.hook_legs() if h.hook_id.endswith('-current')]
    if not found:
        return Outcome('generators', False, 'no *-current hook found in the pre-commit config')

    def one(leg: hooks.HookLeg) -> tuple[str, int, str]:
        code, out = run(leg.argv_on('pre'), repo, env)
        return leg.hook_id, code, out

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(one, found))
    red = [f'{hook} (exit {code}): {_tail(out)}' for hook, code, out in results if code != 0]
    if red:
        return _fail('generators', red)
    return Outcome('generators', True, f'{len(found)} generator hooks current')


def _collect_commands() -> list[tuple[str, list[str], str]]:
    base = ['-m', 'pytest', '--collect-only', '-q', '-p', 'no:cacheprovider']
    return [
        ('unit', [*base, 'tests/unit'], 'backend'),
        ('integration', [*base, 'tests/integration'], 'backend'),
        ('e2e', [*base, *_E2E_URLS, 'backend/tests/e2e/'], '.'),
    ]


_PER_FILE = re.compile(r'^\S+\.py: (\d+)$', re.MULTILINE)
_NODE_ID = re.compile(r'^\S+\.py::\S', re.MULTILINE)
_SUMMARY = re.compile(r'(?:(\d+)/)?(\d+) tests? collected')


def _collected(output: str) -> int:
    """Tests a ``--collect-only`` run collected, in whichever form its verbosity printed them.

    ``backend/pyproject.toml`` addopts already has ``-q``, so ``-q`` here makes ``-qq``: one
    ``file.py: N`` line per file. A single ``-q`` prints node ids, none prints ``N tests collected``
    (``K/N`` when some were deselected: K were selected). Zero means nothing was collected.
    """
    per_file = _PER_FILE.findall(output)
    if per_file:
        return sum(int(n) for n in per_file)
    node_ids = len(_NODE_ID.findall(output))
    if node_ids:
        return node_ids
    summary = _SUMMARY.search(output)
    return int(summary.group(1) or summary.group(2)) if summary else 0


def collect(repo: Path, env: Mapping[str, str], run: Runner) -> Outcome:
    """The unit, integration and e2e suites collect without error and collect something."""
    python = str(repo / 'backend' / 'venv' / 'bin' / 'python')

    def one(item: tuple[str, list[str], str]) -> tuple[str, int, str]:
        suite, args, cwd = item
        code, out = run([python, *args], repo / cwd, env)
        return suite, code, out

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(one, _collect_commands()))
    red: list[str] = []
    counts: list[str] = []
    for suite, code, out in results:
        found = _collected(out)
        if code != 0 or found == 0:
            red.append(f'{suite} (exit {code}): {_tail(out)}')
        else:
            counts.append(f'{suite} {found}')
    return _fail('collect', red) if red else Outcome('collect', True, ', '.join(counts))


def gpu(repo: Path, env: Mapping[str, str], run: Runner) -> Outcome:
    """The granted cards hold the shards planned on them, lazy ones included (``gpu_slots.py check``)."""
    cards = env.get('OT_TEST_SHARD_CARDS', '').split()
    if not cards:
        return Outcome('gpu', False, 'no OT_TEST_SHARD_CARDS: this leg was not granted shard slots')
    kinds = env.get('OT_TEST_SHARD_KINDS', '').split() or ['own'] * len(cards)
    if len(kinds) != len(cards):
        return Outcome(
            'gpu',
            False,
            f'OT_TEST_SHARD_KINDS names {len(kinds)} slot(s) for {len(cards)} card(s): {" ".join(kinds)}',
        )
    holders = collections.Counter(cards)
    lazy = collections.Counter(c for c, k in zip(cards, kinds, strict=True) if k == 'lazy')
    red: list[str] = []
    for card, count in sorted(holders.items()):
        argv = [
            sys.executable,
            'scripts/lib/gpu_slots.py',
            'check',
            card,
            '--holders',
            str(count),
            '--lazy',
            str(lazy[card]),
        ]
        code, out = run(argv, repo, env)
        if code != 0:
            red.append(f'GPU {card} cannot hold {count} stack(s) (exit {code}): {_tail(out)}')
    if red:
        return _fail('gpu', red)
    return Outcome(
        'gpu',
        True,
        f'{len(cards)} shard stack(s), {sum(lazy.values())} lazy, fit on cards '
        f'{" ".join(sorted(set(cards)))}',
    )


def port_blocks(table: model.Table, shards: int) -> list[str]:
    """The ``ports:<block>`` singletons the stack legs hold; ``ports:x-1`` of a sharded leg is x-1..x-N."""
    blocks: set[str] = set()
    for leg in table.legs.values():
        for res in leg.resources:
            if not res.startswith('ports:'):
                continue
            block = res.removeprefix('ports:')
            if leg.sharded and block.endswith('-1'):
                blocks.update(f'{block[:-1]}{i}' for i in range(1, max(shards, 1) + 1))
            else:
                blocks.add(block)
    return sorted(blocks)


def ports(repo: Path, env: Mapping[str, str], run: Runner, legs: Path) -> Outcome:
    """No two blocks overlap, and every block a stack leg holds is free on this host."""
    script = ['python3', 'scripts/lib/port_blocks.py']
    code, out = run([*script, 'check'], repo, env)
    red = [f'blocks overlap: {_tail(out)}'] if code != 0 else []
    shards = len(env.get('OT_TEST_SHARD_CARDS', '').split())
    blocks = port_blocks(model.load(legs), shards)
    for block in blocks:
        code, out = run([*script, 'probe', block], repo, env)
        if code != 0:
            red.append(f'block {block} (exit {code}): {_tail(out)}')
    return _fail('ports', red) if red else Outcome('ports', True, f'{len(blocks)} blocks free')


def image_references(repo: Path) -> list[str]:
    """The literal ``image:`` references of :data:`IMAGE_FILES` (a ``${VAR}`` one is built or chosen later)."""
    refs: dict[str, None] = {}
    for name in IMAGE_FILES:
        for line in (repo / name).read_text(encoding='utf-8').splitlines():
            found = _IMAGE.match(line)
            if found and '${' not in found.group(1):
                refs.setdefault(found.group(1))
    return list(refs)


def images(repo: Path, env: Mapping[str, str], run: Runner) -> Outcome:
    """Every third-party image is local; one that is not is pulled now."""
    refs = image_references(repo)

    def docker(args: list[str]) -> tuple[int, str]:
        code, out = run(['docker', *args], repo, env)
        return code, out.strip()

    failed = prewarm.ensure(
        refs, docker, repo / '.test-matrix' / 'pipeline' / 'preflight-images.json'
    )
    if failed:
        return _fail('images', [f'cannot pull {ref}' for ref in failed])
    return Outcome('images', True, f'{len(refs)} images local')


def run_all(
    repo: Path, legs: Path, env: Mapping[str, str] | None = None, run: Runner = run_process
) -> list[Outcome]:
    """Every check, concurrently; the order of the result is the order below."""
    env = os.environ if env is None else env
    checks: list[Callable[[], Outcome]] = [
        lambda: generators(repo, env, run),
        lambda: collect(repo, env, run),
        lambda: gpu(repo, env, run),
        lambda: ports(repo, env, run, legs),
        lambda: images(repo, env, run),
    ]
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(checks)) as pool:
        return list(pool.map(lambda check: check(), checks))


def report(outcomes: list[Outcome]) -> int:
    """Print one line per check; 0 when every check passed, 1 otherwise."""
    for item in outcomes:
        sys.stdout.write(f'{"PASS" if item.ok else "FAIL"} {item.name}: {item.detail}\n')
    return 0 if all(item.ok for item in outcomes) else 1
