#!/usr/bin/env python3
"""Shard the two pre-commit legs of test-matrix.sh into one pipeline leg per hook id.

Leg 1.1 runs ``SKIP=$SUPERSEDED_COMMIT_HOOKS safe-precommit.sh run --all-files`` and leg 1.1b
runs ``SKIP=$ENGINE_GATE_HOOKS,$CHART_GATE_HOOKS safe-precommit.sh run --all-files --hook-stage
pre-push``. ``test-matrix.sh`` reads the skip lists from ``.github/workflows/pre-commit.yml``;
this module reads the same lines, so the shards cannot drift from the legs they replace. The
engine gate hooks are owned by the 1.1e legs and the chart gate (``helm-static``, the same
``deploy/helm/tests/static.sh``) by leg 1.11, so neither appears here.

A shard is ``pre-commit run <hook-id> --all-files [--hook-stage pre-push]``
(https://pre-commit.com/#pre-commit-run). A hook with no ``stages`` takes ``default_stages``,
and a repeated id with different stages is two entries that run per stage
(https://pre-commit.com/#confining-hooks-to-run-at-certain-stages).

Each shard takes its own ``safe-precommit.sh`` lock file. The default lock is one exclusive,
non-blocking lock per git dir, so shards sharing it would refuse each other. ``--all-files``
runs do not stash the tree, which is the hazard that lock exists for.

Usage: ``python3 -I scripts/pipeline/hooks.py list [--stage pre-commit|pre-push] [--json]``
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG = REPO_ROOT / '.pre-commit-config.yaml'
WORKFLOW = REPO_ROOT / '.github' / 'workflows' / 'pre-commit.yml'
LOCK_DIR = '.test-matrix/pipeline/locks'

STAGES = ('pre-commit', 'pre-push')
#: The workflow variables test-matrix.sh skips for each leg (1.1 and 1.1b).
SKIP_VARIABLE = {
    'pre-commit': ('SUPERSEDED_COMMIT_HOOKS',),
    'pre-push': ('ENGINE_GATE_HOOKS', 'CHART_GATE_HOOKS'),
}
LEG_PREFIX = {'pre-commit': 'hooks-commit', 'pre-push': 'hooks-push'}

#: Measured walls for the hooks that are not cheap; everything else is small. Value: (cpu cores,
#: expected seconds). The seconds are medians of the PASS walls of the prep runs of 2026-12-20
#: (``.test-matrix/pipeline/*/timeline.tsv``, REUSED rows left out); ``ot-pipeline`` replaces them
#: with the medians of its own last runs (``durations.json``) as soon as there are any, so this
#: table only orders the first run on a new host. The cores are what the hook can use:
#: eslint-typed runs ``--concurrency`` workers (set below to match), the rest are one process or
#: a pre-commit xargs fan-out that more than 4 cores does not shorten.
HEAVY: dict[tuple[str, str], tuple[int, int]] = {
    ('pre-push', 'frontend-build'): (8, 444),
    ('pre-push', 'eslint-typed'): (4, 398),
    # 18-21 s with 4 workers on 4 pinned cores, load 27 (2026-12-20); 9 s with 8 workers.
    ('pre-commit', 'audit-tests'): (4, 20),
    ('pre-commit', 'shellcheck'): (4, 269),
    ('pre-push', 'guard-rust-unused-pub'): (2, 226),
    ('pre-push', 'gitleaks'): (2, 195),
    ('pre-push', 'guard-hidden-mypy'): (2, 155),
    ('pre-push', 'guard-usage'): (2, 124),
    ('pre-commit', 'mypy'): (8, 57),
}
DEFAULT_COST = (2, 20)
#: Environment a hook is given beside its lock: the variable that sizes its own worker pool, set to
#: the cores the leg is pinned to, so a hook never runs more workers than it holds cores.
CORE_ENV: dict[tuple[str, str], str] = {('pre-push', 'eslint-typed'): 'ESLINT_TYPED_CONCURRENCY'}
#: The same for the guards that scan over a process pool (scripts/guards/_ast_scan.py, audit_tests),
#: which default to min(8, cpus). Set on every leg: any other hook ignores it, and a guard that
#: starts using the pool needs no row here.
POOL_WORKERS_ENV = 'OT_AUDIT_WORKERS'


@dataclass(frozen=True)
class HookLeg:
    """One pre-commit hook id at one stage, runnable alone."""

    stage: str
    hook_id: str
    cpu: int
    expected_s: int

    @property
    def leg_id(self) -> str:
        """Pipeline leg id, ``hooks-commit:<id>`` or ``hooks-push:<id>``."""
        return f'{LEG_PREFIX[self.stage]}:{self.hook_id}'

    @property
    def argv(self) -> list[str]:
        """Command line that runs this one hook alone on its own safe-precommit lock."""
        return self.argv_on(LEG_PREFIX[self.stage])

    def argv_on(self, lock_prefix: str) -> list[str]:
        """The same command on the lock ``<lock_prefix>-<id>.lock`` (a second caller of one hook)."""
        lock = f'{LOCK_DIR}/{lock_prefix}-{self.hook_id}.lock'
        sized = CORE_ENV.get((self.stage, self.hook_id))
        argv = [
            'env',
            f'OT_PRECOMMIT_LOCK={lock}',
            f'{POOL_WORKERS_ENV}={self.cpu}',
            *([f'{sized}={self.cpu}'] if sized else []),
            'scripts/dev/safe-precommit.sh',
            'run',
            self.hook_id,
            '--all-files',
        ]
        if self.stage == 'pre-push':
            argv += ['--hook-stage', 'pre-push']
        return argv


def skip_hooks(stage: str, workflow_path: Path = WORKFLOW) -> set[str]:
    """Hook ids the leg for ``stage`` skips, read as test-matrix.sh's sed does."""
    text = workflow_path.read_text()
    skipped: set[str] = set()
    for name in SKIP_VARIABLE[stage]:
        match = re.search(rf'^  {name}: (.*)$', text, re.MULTILINE)
        if not match:
            raise ValueError(f'{name} not found in {workflow_path}')
        skipped |= {item for item in match.group(1).strip().split(',') if item}
    return skipped


def stage_hook_ids(stage: str, config_path: Path = CONFIG) -> list[str]:
    """Hook ids that run at ``stage``, in config order, each once."""
    config = yaml.safe_load(config_path.read_text())
    default = config.get('default_stages') or list(STAGES)
    seen: dict[str, None] = {}
    for repo in config['repos']:
        for hook in repo['hooks']:
            if stage in (hook.get('stages') or default):
                seen.setdefault(hook['id'])
    return list(seen)


def hook_legs(
    stage: str | None = None,
    config_path: Path = CONFIG,
    workflow_path: Path = WORKFLOW,
) -> list[HookLeg]:
    """One leg per hook id and stage that legs 1.1 and 1.1b would run, commit stage first."""
    legs: list[HookLeg] = []
    for current in (stage,) if stage else STAGES:
        skipped = skip_hooks(current, workflow_path)
        for hook_id in stage_hook_ids(current, config_path):
            if hook_id in skipped:
                continue
            cpu, seconds = HEAVY.get((current, hook_id), DEFAULT_COST)
            legs.append(HookLeg(current, hook_id, cpu, seconds))
    return legs


def main(argv: list[str]) -> int:
    """Entry point: ``list`` prints the legs."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)
    listing = sub.add_parser('list', help='print the legs')
    listing.add_argument('--stage', choices=STAGES)
    listing.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    legs = hook_legs(args.stage)
    if args.json:
        rows = [
            {'id': x.leg_id, 'command': x.argv, 'cpu': x.cpu, 'expected_s': x.expected_s}
            for x in legs
        ]
        print(json.dumps(rows, indent=1))
    else:
        for leg in legs:
            print(f'{leg.leg_id}\tcpu:{leg.cpu}\t{leg.expected_s}s')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
