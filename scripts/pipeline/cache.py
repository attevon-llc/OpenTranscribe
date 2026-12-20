#!/usr/bin/env python3
"""Content keys and the PASS-only result store of the test pipeline.

A leg that passed on identical inputs is not run again: its earlier PASS is reported as REUSED,
with a pointer to the run that proved it. The key copies the action-cache model of Bazel (an
action is its command line, its declared inputs and its allowed environment;
https://bazel.build/remote/caching) and of Turborepo (a task hash covers its inputs, the global
dependencies and the declared environment;
https://turborepo.dev/docs/crafting-your-repository/caching)::

    key = sha256("v1" | leg | command | runner_hash | inputs_digest | env_fingerprint | extra)

* ``inputs_digest`` L1 is ``git rev-parse HEAD^{tree}`` (https://git-scm.com/docs/gitrevisions):
  the content, not the commit, so an amended message keeps the key. L2 hashes ``git ls-files -s``
  over the leg's pathspec globs plus ``GLOBAL_INPUTS`` (glob magic as in
  https://git-scm.com/docs/gitglossary#Documentation/gitglossary.txt-aiddefpathspecapathspec),
  and is allowed only for a leg whose closure proof (``closure``) has not demoted it.
* A tree with any change ``git status --porcelain`` reports (untracked files included) yields
  no key and no record: what ran is not a commit.
* Only PASS is ever recorded, atomically (``Path.replace``, which is ``os.replace``). FAIL, SKIP/NOT MEASURED, BLOCKED,
  ABORT and HARNESS FAILED never are, so a skip can never come back as a pass.

Standalone on purpose (standard library only, ``python3 -I`` safe), so bash callers and the
pipeline runner share this code::

    cache.py key --leg ID --command TEXT [--level L1|L2 --glob G...] [--env-class C...]
                 [--entry PATH...] [--images-from LEGS_TSV] [--json]
    cache.py lookup KEY [--field NAME]
    cache.py record --key KEY --tree TREE --leg ID --verdict V --run-dir DIR [--log F] [--wall S]
    cache.py tripwire --key KEY --verdict V
    cache.py closure --leg ID --dep-info-dir DIR --glob G...
    cache.py expire [--days 30] [--yes]

Exit: 0 ok (``lookup``: a PASS exists) · 1 ``lookup`` miss, ``tripwire`` fired, ``closure``
failed · 2 misuse · 3 dirty or changed tree (no key, no record).
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import datetime as dt
import getpass
import hashlib
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path

SCHEMA = 'v1'
CACHE_ENV = 'OT_RESULT_CACHE_DIR'
# Files every L2 leg depends on, whatever its own globs say (plan section 4.1).
GLOBAL_INPUTS = (
    '.pre-commit-config.yaml',
    'backend/requirements*.txt',
    'frontend/package-lock.json',
    'engine/Cargo.lock',
    'engine/rust-toolchain.toml',
    'scripts/lib/**',
    'scripts/pipeline/**',
)
# The declared environment (Bazel's --action_env, Turborepo's env): variables that steer the
# wrapped scripts. Broad on purpose: an extra variable can only cause a miss, never a stale pass.
ENV_PREFIXES = (
    'OT_',
    'RELEASE_',
    'PRE_COMMIT',
    'CARGO_',
    'RUST',
    'PYTEST',
    'NODE_',
    'NPM_CONFIG_',
    'DOCKER_',
    'COMPOSE_',
    'CUDA_',
    'NVIDIA_',
    'TRIVY_',
    'GRYPE_',
)
ENV_NAMES = ('SKIP', 'PYTHONPATH', 'FIPS_MODE', 'TEST_MEDIA_DIR')
TIMEOUT_S = 120

Run = Callable[[Sequence[str], Path], str]


class DirtyTreeError(RuntimeError):
    """The working tree differs from HEAD, so no key describes what would run."""


def git(repo: Path, *args: str) -> str:
    """Run git in ``repo`` and return stdout without the trailing newline."""
    done = subprocess.run(
        ['git', '-C', str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        timeout=TIMEOUT_S,
    )
    return done.stdout.rstrip('\n')


def clean_tree(repo: Path) -> str:
    """Return ``HEAD^{tree}`` of a clean checkout; raise DirtyTreeError otherwise."""
    if git(repo, 'status', '--porcelain'):
        raise DirtyTreeError(f'{repo}: the working tree has changes; no key and no record')
    return git(repo, 'rev-parse', 'HEAD^{tree}')


def _sha(text: str | bytes) -> str:
    return hashlib.sha256(text.encode() if isinstance(text, str) else text).hexdigest()


def _pathspecs(globs: Iterable[str]) -> list[str]:
    return [f':(glob){g}' for g in globs]


def l2_digest(repo: Path, globs: Sequence[str]) -> str:
    """Hash blob ids and paths of the tracked files matching ``globs`` plus GLOBAL_INPUTS.

    Called on a clean tree only, where the index equals HEAD, so ``git ls-files -s`` lists the
    committed blobs. A declared glob that matches nothing is refused: it is a typo, and a typo
    in an input list is exactly how a key stops covering what a leg reads.
    """
    for glob in globs:
        if not git(repo, 'ls-files', '--', *_pathspecs([glob])):
            raise ValueError(f'L2 glob {glob!r} matches no tracked file')
    listing = git(repo, 'ls-files', '-s', '--', *_pathspecs([*globs, *GLOBAL_INPUTS]))
    return _sha(listing)


def entry_scripts(command: str, repo: Path) -> list[str]:
    """The tracked repository files a command line names (its entry scripts), in order, once each.

    Only relative paths of tracked files count: an absolute path or an untracked file (a log the
    leg appends to) is data the leg writes, not code that interprets it.
    """
    tracked = set(git(repo, 'ls-files', '-z').split('\0'))
    found: list[str] = []
    for token in re.findall(r'[\w./-]+', command):
        rel = token.removeprefix('./')
        if '/' in rel and not rel.startswith('/') and rel in tracked and rel not in found:
            found.append(rel)
    return found


def runner_hash(repo: Path, entries: Iterable[str]) -> str:
    """Hash the files that interpret a leg: ``scripts/pipeline/*.py`` and its entry scripts."""
    paths = sorted(
        {
            *(p.relative_to(repo).as_posix() for p in (repo / 'scripts' / 'pipeline').glob('*.py')),
            *entries,
        }
    )
    lines = []
    for rel in paths:
        path = repo / rel
        if not path.is_file():
            raise FileNotFoundError(f'runner file {rel} does not exist')
        lines.append(f'{rel}\t{_sha(path.read_bytes())}')
    return _sha('\n'.join(lines))


def declared_env(environ: Mapping[str, str]) -> str:
    """The declared environment as sorted NAME=value lines."""
    names = sorted(n for n in environ if n in ENV_NAMES or n.startswith(ENV_PREFIXES))
    return '\n'.join(f'{n}={environ[n]}' for n in names)


def run_tool(argv: Sequence[str], cwd: Path) -> str:
    """Return a tool's output for a fingerprint; a missing or failing tool is stated, not raised."""
    try:
        done = subprocess.run(
            list(argv), cwd=cwd, capture_output=True, text=True, timeout=TIMEOUT_S, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f'unavailable: {argv[0]}: {type(exc).__name__}'
    return f'rc={done.returncode}\n{done.stdout.strip()}'


def _file_digest(path: Path) -> str:
    return _sha(path.read_bytes()) if path.is_file() else f'missing: {path.name}'


def _hook_repos(repo: Path) -> str:
    """Rows of pre-commit's cache db whose rev appears in this tree's config."""
    config = (repo / '.pre-commit-config.yaml').read_text(encoding='utf-8')
    home = os.environ.get('PRE_COMMIT_HOME') or str(Path.home() / '.cache' / 'pre-commit')
    db = Path(home) / 'db.db'
    if not db.is_file():
        return 'missing: pre-commit db'
    with contextlib.closing(sqlite3.connect(f'file:{db}?mode=ro', uri=True)) as conn:
        rows = conn.execute('SELECT repo, ref FROM repos ORDER BY repo, ref').fetchall()
    return '\n'.join(f'{r}@{ref}' for r, ref in rows if ref in config)


def env_fingerprint(classes: Iterable[str], repo: Path, run: Run = run_tool) -> str:
    """The text of each environment class's fingerprint (plan section 4.1 table)."""
    py = str(repo / 'backend' / 'venv' / 'bin' / 'python')
    out: list[str] = []
    for cls in sorted(set(classes)):
        parts: list[str] = []
        if cls == 'python':
            freeze = run([py, '-m', 'pip', 'freeze', '--all'], repo)
            parts += [run([py, '-VV'], repo), 'pip-freeze ' + _sha(freeze)]
        elif cls == 'node':
            lock = repo / 'frontend' / 'node_modules' / '.package-lock.json'
            parts += [run(['node', '-v'], repo), 'node_modules ' + _file_digest(lock)]
        elif cls == 'rust':
            cwd = repo / 'engine' if (repo / 'engine').is_dir() else repo
            parts += [
                run(argv, cwd)
                for argv in (['rustc', '-Vv'], ['cargo', '-V'], ['cargo', 'nextest', '--version'])
            ]
        elif cls == 'hooks':
            pre_commit = repo / 'backend' / 'venv' / 'bin' / 'pre-commit'
            parts += [
                run([str(pre_commit), '--version'], repo),
                _hook_repos(repo),
                run(['shellcheck', '--version'], repo),
            ]
        elif cls == 'stack':
            parts += [
                run(['docker', 'version', '--format', '{{.Server.Version}}'], repo),
                run(['docker', 'compose', 'version', '--short'], repo),
                run(
                    [
                        'nvidia-smi',
                        '--query-gpu=index,name,driver_version',
                        '--format=csv,noheader',
                    ],
                    repo,
                ),
            ]
        elif cls == 'scan':
            # A vulnerability verdict ages with the advisory databases, which update daily: the
            # scanner versions and the UTC day enter the key, so a scan is never reused across days.
            parts += [run(['trivy', '--version'], repo), run(['grype', 'version'], repo)]
            parts.append('day ' + dt.datetime.now(dt.UTC).date().isoformat())
        else:
            raise ValueError(f'unknown environment class {cls!r}')
        out.append(f'[{cls}]\n' + '\n'.join(parts))
    return '\n'.join(out)


def images_of(legs_tsv: Path) -> str:
    """Sorted ``tag<TAB>image id`` rows of a release legs.tsv (the S inputs of a stack leg)."""
    rows = []
    for line in legs_tsv.read_text(encoding='utf-8').splitlines():
        cols = line.split('\t')
        if len(cols) >= 5:
            rows.append(f'{cols[3]}\t{cols[4]}')
    if not rows:
        raise ValueError(f'{legs_tsv} names no image')
    return '\n'.join(sorted(rows))


@dataclasses.dataclass(frozen=True)
class Key:
    """A computed key and the tree it was computed on."""

    key: str
    tree: str
    level: str
    parts: dict[str, str]


def compute_key(
    repo: Path,
    leg: str,
    command: str,
    *,
    level: str = 'L1',
    globs: Sequence[str] = (),
    env_classes: Sequence[str] = (),
    entries: Sequence[str] | None = None,
    extra: str = '',
    store: Store | None = None,
    environ: Mapping[str, str] | None = None,
    run: Run = run_tool,
) -> Key:
    """Compute a leg's key; raise DirtyTreeError on a dirty tree. A demoted L2 leg uses L1."""
    tree = clean_tree(repo)
    if level == 'L2' and store is not None and store.l2_demoted(leg):
        level = 'L1'
    if level == 'L1':
        inputs = f'L1 {tree}'
    elif level == 'L2':
        if not globs:
            raise ValueError(f'leg {leg}: L2 needs its input globs')
        inputs = f'L2 {l2_digest(repo, globs)}'
    else:
        raise ValueError(f'unknown inputs level {level!r}')
    parts = {
        'schema': SCHEMA,
        'leg': leg,
        'command': command,
        'runner': runner_hash(repo, entry_scripts(command, repo) if entries is None else entries),
        'inputs': inputs,
        'env': _sha(
            declared_env(os.environ if environ is None else environ)
            + '\n'
            + env_fingerprint(env_classes, repo, run)
        ),
        'extra': _sha(extra),
    }
    key = _sha('\x1f'.join(f'{k}={v}' for k, v in parts.items()))
    return Key(key=key, tree=tree, level=level, parts=parts)


def default_store_root(repo: Path) -> Path:
    """``$OT_RESULT_CACHE_DIR``, else the main checkout's ``.test-matrix/cache/v1`` (shared by worktrees)."""
    if os.environ.get(CACHE_ENV):
        return Path(os.environ[CACHE_ENV])
    common = Path(git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir'))
    return common.parent / '.test-matrix' / 'cache' / SCHEMA


class Store:
    """The result store: one JSON record per PASS key, plus L2 demotion markers."""

    def __init__(self, root: Path) -> None:
        """Use ``root`` as the store directory (created on first write)."""
        self.root = root

    def path(self, key: str) -> Path:
        """Where the record of ``key`` lives."""
        if not re.fullmatch(r'[0-9a-f]{64}', key):
            raise ValueError(f'not a key: {key!r}')
        return self.root / key[:2] / f'{key}.json'

    def lookup(self, key: str) -> dict[str, object] | None:
        """The PASS record of ``key``, or None. A record that is not a PASS of this key is ignored."""
        try:
            rec = json.loads(self.path(key).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None
        ok = isinstance(rec, dict) and rec.get('key') == key and rec.get('verdict') == 'PASS'
        return rec if ok and rec.get('schema') == SCHEMA else None

    def record(self, rec: Mapping[str, object]) -> Path | None:
        """Write ``rec`` atomically when its verdict is PASS; anything else is never written."""
        if rec.get('verdict') != 'PASS':
            return None
        target = self.path(str(rec['key']))
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=target.parent, prefix='.tmp-', suffix='.json')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as fh:
                json.dump({**rec, 'schema': SCHEMA}, fh, indent=1, sort_keys=True)
            Path(tmp).replace(target)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return target

    def _demotion(self, leg: str) -> Path:
        return self.root / 'l2-demoted' / re.sub(r'[^\w.-]', '_', leg)

    def demote_l2(self, leg: str, reason: str) -> None:
        """Make ``leg`` fall back to L1 keys until the marker is removed."""
        marker = self._demotion(leg)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(reason + '\n', encoding='utf-8')

    def l2_demoted(self, leg: str) -> bool:
        """True when a closure check found ``leg`` reading outside its L2 globs."""
        return self._demotion(leg).is_file()

    def expire(self, days: int, *, apply: bool, now: dt.datetime | None = None) -> list[Path]:
        """Records older than ``days`` whose run directory is gone; deleted only with ``apply``."""
        cutoff = (now or dt.datetime.now(dt.UTC)) - dt.timedelta(days=days)
        stale = []
        for path in sorted(self.root.glob('??/*.json')):
            try:
                rec = json.loads(path.read_text(encoding='utf-8'))
                when = dt.datetime.fromisoformat(str(rec['utc']))
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if when < cutoff and not Path(str(rec.get('run_dir', ''))).is_dir():
                stale.append(path)
                if apply:
                    path.unlink(missing_ok=True)
        return stale


def record_pass(
    repo: Path,
    store: Store,
    *,
    key: str,
    tree: str,
    leg: str,
    verdict: str,
    run_dir: str,
    log: str = '',
    junit: Sequence[str] = (),
    wall_s: float = 0,
) -> Path | None:
    """Record a leg's PASS when the tree is still the one its key was computed on.

    Raises DirtyTreeError when the leg left the tree dirty or HEAD moved under it: the PASS
    then proved a tree other than the key's.
    """
    if verdict != 'PASS':
        return None
    now = clean_tree(repo)
    if now != tree:
        raise DirtyTreeError(f'tree changed during leg {leg}: key tree {tree}, now {now}')
    return store.record(
        {
            'leg': leg,
            'key': key,
            'verdict': verdict,
            'commit': git(repo, 'rev-parse', 'HEAD'),
            'tree': tree,
            'run_dir': run_dir,
            'log': log,
            'junit': list(junit),
            'wall_s': wall_s,
            'utc': dt.datetime.now(dt.UTC).isoformat(timespec='seconds'),
            'host': socket.gethostname(),
            'operator': getpass.getuser(),
        }
    )


def tripwire(store: Store, key: str, verdict: str) -> str | None:
    """The alarm text when a full run's verdict contradicts a stored PASS of the same key."""
    rec = store.lookup(key)
    if rec is None or verdict == 'PASS':
        return None
    return (
        f'TRIPWIRE: leg {rec.get("leg")} is {verdict} on key {key}, which {rec.get("run_dir")} '
        'recorded as PASS: the key does not cover an input; fix the key model before releasing'
    )


def parse_dep_info(text: str) -> set[str]:
    r"""Every path a rustc/cargo dep-info file names (targets and prerequisites; ``\ `` escapes a space)."""
    paths: set[str] = set()
    for line in text.replace('\\\n', ' ').splitlines():
        if not line.strip() or line.startswith('#'):
            continue
        tokens = [t.replace('\\ ', ' ') for t in re.findall(r'(?:\\ |[^\s])+', line)]
        paths.update(t.rstrip(':') for t in tokens if t.rstrip(':'))
    return paths


def closure_outside(repo: Path, read_paths: Iterable[str], globs: Sequence[str]) -> list[str]:
    """Tracked files the leg read that its L2 globs plus GLOBAL_INPUTS do not cover.

    Untracked and ignored files (build output, OUT_DIR) are not inputs of the tree and are left
    to the environment fingerprint; files outside the checkout are covered by the lockfiles.
    """
    root = repo.resolve()
    rel = set()
    for p in read_paths:
        path = Path(p) if Path(p).is_absolute() else root / p
        with contextlib.suppress(ValueError):
            rel.add(path.resolve().relative_to(root).as_posix())
    tracked = set(git(repo, 'ls-files', '-z').split('\0'))
    covered = set(
        git(repo, 'ls-files', '-z', '--', *_pathspecs([*globs, *GLOBAL_INPUTS])).split('\0')
    )
    return sorted((rel & tracked) - covered)


def _cli(argv: Sequence[str]) -> int:
    ap = argparse.ArgumentParser(prog='cache.py', description=__doc__.split('\n\n')[0])
    ap.add_argument('--repo', type=Path, default=Path.cwd())
    sub = ap.add_subparsers(dest='cmd', required=True)
    k = sub.add_parser('key')
    k.add_argument('--leg', required=True)
    k.add_argument('--command', required=True)
    k.add_argument('--level', default='L1', choices=('L1', 'L2'))
    k.add_argument('--glob', action='append', default=[])
    k.add_argument('--env-class', action='append', default=[])
    k.add_argument(
        '--entry', action='append', default=[], help='added to the scripts the command names'
    )
    k.add_argument('--images-from', type=Path)
    k.add_argument('--json', action='store_true')
    lk = sub.add_parser('lookup')
    lk.add_argument('key')
    lk.add_argument('--field', help='print only this field of the record')
    r = sub.add_parser('record')
    for name in ('--key', '--tree', '--leg', '--verdict', '--run-dir'):
        r.add_argument(name, required=True)
    r.add_argument('--log', default='')
    r.add_argument('--junit', action='append', default=[])
    r.add_argument('--wall', type=float, default=0)
    t = sub.add_parser('tripwire')
    t.add_argument('--key', required=True)
    t.add_argument('--verdict', required=True)
    c = sub.add_parser('closure')
    c.add_argument('--leg', required=True)
    c.add_argument('--dep-info-dir', type=Path, required=True)
    c.add_argument('--glob', action='append', required=True)
    p = sub.add_parser('expire')
    p.add_argument('--days', type=int, default=30)
    p.add_argument('--yes', action='store_true')
    args = ap.parse_args(argv)
    repo: Path = args.repo.resolve()
    store = Store(default_store_root(repo))
    try:
        return _dispatch(args, repo, store)
    except DirtyTreeError as exc:
        print(f'cache.py: {exc}', file=sys.stderr)
        return 3
    except (ValueError, FileNotFoundError) as exc:
        print(f'cache.py: {exc}', file=sys.stderr)
        return 2


def _dispatch(args: argparse.Namespace, repo: Path, store: Store) -> int:
    if args.cmd == 'key':
        extra = images_of(args.images_from) if args.images_from else ''
        k = compute_key(
            repo,
            args.leg,
            args.command,
            level=args.level,
            globs=args.glob,
            env_classes=args.env_class,
            entries=[*entry_scripts(args.command, repo), *args.entry],
            extra=extra,
            store=store,
        )
        print(json.dumps(dataclasses.asdict(k)) if args.json else f'{k.key}\t{k.tree}')
        return 0
    if args.cmd == 'lookup':
        rec = store.lookup(args.key)
        if rec is not None:
            print(rec.get(args.field, '') if args.field else json.dumps(rec, sort_keys=True))
        return 0 if rec is not None else 1
    if args.cmd == 'record':
        written = record_pass(
            repo,
            store,
            key=args.key,
            tree=args.tree,
            leg=args.leg,
            verdict=args.verdict,
            run_dir=args.run_dir,
            log=args.log,
            junit=args.junit,
            wall_s=args.wall,
        )
        print(
            f'recorded {written}'
            if written
            else f'not recorded: verdict {args.verdict} is never cached'
        )
        return 0
    if args.cmd == 'tripwire':
        alarm = tripwire(store, args.key, args.verdict)
        if alarm:
            print(alarm, file=sys.stderr)
        return 1 if alarm else 0
    if args.cmd == 'closure':
        read: set[str] = set()
        for dep in sorted(args.dep_info_dir.rglob('*.d')):
            read |= parse_dep_info(dep.read_text(encoding='utf-8', errors='replace'))
        if not read:
            raise ValueError(
                f'no dep-info paths under {args.dep_info_dir}: nothing proves the closure'
            )
        outside = closure_outside(repo, read, args.glob)
        if outside:
            store.demote_l2(args.leg, 'reads outside its globs: ' + ' '.join(outside))
            print(
                f'closure FAILED for {args.leg}; L2 demoted to L1. Outside the globs:',
                file=sys.stderr,
            )
            print('\n'.join(f'  {p}' for p in outside), file=sys.stderr)
            return 1
        print(f'closure holds for {args.leg}: {len(read)} dep-info paths inside the globs')
        return 0
    stale = store.expire(args.days, apply=args.yes)
    verb = 'removed' if args.yes else 'would remove'
    for path in stale:
        print(f'  {verb} result record: {path}')
    if not stale:
        print('  none')
    return 0


if __name__ == '__main__':
    sys.exit(_cli(sys.argv[1:]))
