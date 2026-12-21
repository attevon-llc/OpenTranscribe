#!/usr/bin/env python3
"""Pre-commit guard: a file belongs in the folder the layout standard names for it.

One script, five rules (``--rule``), each with its own baseline ``baselines/layout_<rule>.txt``
that only shrinks and ends empty; an accepted exception is a reasoned line in
``allowlists/layout_<rule>.txt``. A baseline line is ``path<TAB>1<TAB>reason``. The guard reads
``git ls-files`` and nothing else. Standards: ``docs/design/repo-hardening/00-layout-standards.md``
(L1 to L4, L6) and ``00-structural-decisions.md`` (D1).

* ``root``: every tracked root entry is in the D1 allowlist.
* ``scripts``: L3 rules 1 and 2: no loose file at the top of ``scripts/`` but its two guides;
  a script name is pure kebab-case or pure snake_case (never mixed or a third style); an
  importable Python module (in a package folder) is snake_case.
* ``backend``: L1 rules 1, 4, 7: only domain folders at the top of ``services/``,
  ``api/endpoints/`` and ``tasks/`` (a domain folder has ``__init__.py``; no ``base.py`` in
  ``tasks/``); Python modules and packages under ``backend/app`` are snake_case; the top of
  ``backend/app`` and of ``backend/`` is a fixed list.
* ``frontend``: L2 rules 1, 2, 6: only domain folders (camelCase) at the top of ``components/``,
  ``stores/`` and ``lib/``; the top of ``src/`` and of ``frontend/`` is a fixed list.
* ``tests``: L4 rules 1, 2: the top of ``backend/tests/unit/`` and of ``backend/tests/`` holds
  only ``conftest.py``, ``__init__.py`` and a guide.

The hook runs over the whole tracked tree (``pass_filenames: false``).
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _baseline
from check_file_size import tracked_files

REPO_ROOT = Path(__file__).resolve().parents[2]
BASELINE_DIR = REPO_ROOT / 'scripts' / 'guards' / 'baselines'

GUIDES = frozenset({'CLAUDE.md', 'README.md'})

#: D1: the entries a tracked repo root may hold.
ROOT_ALLOWED = frozenset(
    {
        # directories
        '.claude',
        '.github',
        'backend',
        'frontend',
        'engine',
        'docs',
        'docs-site',
        'scripts',
        'deploy',
        'nginx',
        'security',
        # project files
        'README.md',
        'LICENSE',
        'NOTICE',
        'SECURITY.md',
        'CHANGELOG.md',
        'CLAUDE.md',
        'VERSION',
        # user contract
        'docker-compose.yml',
        'opentranscribe.sh',
        'setup-opentranscribe.sh',
        'release-manifest.txt',
        '.env.example',
        # developer entry
        'opentr.sh',
        'pyproject.toml',
        # tool configuration found by path
        '.gitignore',
        '.gitattributes',
        '.gitleaks.toml',
        '.hadolint.yaml',
        '.markdownlint-cli2.jsonc',
        '.pre-commit-config.yaml',
        '.shellcheckrc',
        '.git-blame-ignore-revs',
    }
)

#: L1 rule 1: the three layer folders that hold domain folders only.
BACKEND_DOMAIN_LAYERS = ('backend/app/services', 'backend/app/api/endpoints', 'backend/app/tasks')
BACKEND_LAYER_FILES = frozenset({'__init__.py', 'router.py', *GUIDES})
#: L1 table: the fixed top of ``backend/app``.
BACKEND_APP_ALLOWED = frozenset(
    {
        'api',
        'services',
        'tasks',
        'models',
        'schemas',
        'db',
        'core',
        'auth',
        'middleware',
        'engine_client',
        'internal_rpc',
        'startup',
        'utils',
        'scripts',
        'legal',
        'privacy_templates',
        'transcription',  # BE-1 decides its fate
        'main.py',
        'initial_data.py',
        *GUIDES,
    }
)
#: L1 rule 7: the fixed top of ``backend/``.
BACKEND_TOP_DIRS = frozenset({'app', 'tests', 'alembic', 'scripts', 'docker', 'third_party'})
BACKEND_TOP_FILES = frozenset(
    {
        'alembic.ini',
        '.dockerignore',
        'pyproject.toml',
        'deptry.toml',
        'openapi.json',
        *GUIDES,
    }
)
BACKEND_TOP_PATTERNS = (
    re.compile(r'Dockerfile(\..+)?'),
    re.compile(r'requirements(-[a-z-]+)?\.txt'),
)

#: L2 rule 1: layer folders under ``frontend/src`` that hold domain folders only.
FRONTEND_DOMAIN_LAYERS = ('frontend/src/components', 'frontend/src/stores', 'frontend/src/lib')
FRONTEND_LAYER_FILES = frozenset({'index.ts', *GUIDES})
#: Contract C20 (README.md of the hardening plan): core modules the managed-edition overlay imports
#: by alias keep their flat path, and a module's tests sit beside it.
FRONTEND_SEAM_MODULES = {
    'frontend/src/lib': ('axios', 'edition'),
    'frontend/src/stores': ('capabilities', 'locale', 'settingsModalStore', 'toast'),
}
#: L2 rule 2: files SvelteKit and the test set-up read from the top of ``src/``.
FRONTEND_SRC_FILES = frozenset(
    {'app.html', 'env.ts', 'hooks.client.ts', 'test-setup.ts', 'test-network-guard.ts', *GUIDES}
)
FRONTEND_SRC_DIRS = frozenset(
    {
        'assets',
        'build-checks',
        'components',
        'conventions',
        'lib',
        'routes',
        'stores',
        'styles',
        'test-mocks',
    }
)
#: L2 rule 6: the fixed top of ``frontend/``: configs the tools find by path, the Docker and nginx
#: files and their entry scripts, the folders, the two docs.
FRONTEND_TOP_DIRS = frozenset(
    {'scripts', 'src', 'static', 'docker-entrypoint.d', 'ffmpeg-wasm-build'}
)
FRONTEND_TOP_FILES = frozenset(
    {
        'eslint.config.js',
        'eslint.typed.config.js',
        'kit.config.js',
        'knip.json',
        'knip.production.json',
        '.madgerc',
        'madge.webpack.cjs',
        'nginx.conf',
        'nginx-pki.conf',
        '.nvmrc',
        'package.json',
        'package-lock.json',
        '.prettierignore',
        '.prettierrc',
        'stylelint.config.mjs',
        'test-audit-allowlist.txt',
        'tsconfig.json',
        'tsconfig.node.json',
        'tsconfig.ratchets.json',
        'vite.config.ts',
        'vitest.config.ts',
        'docker-entrypoint.dev.sh',
        '.dockerignore',
        *GUIDES,
    }
)
FRONTEND_TOP_PATTERNS = (re.compile(r'Dockerfile\..+'),)

#: L4 rules 1 and 2.
# shard_manifest.py stays at the top because pytest loads it as `-p tests.shard_manifest` (L4 rule 2);
# backend/tests/.env.test.example sits beside the conftest that reads it (ROOT-3's move-map row).
# app_plan, library_plan and plan_worlds are imported by bare name and refuse a second module object
# (TST-8 ruling T1), so they stay beside the conftest that puts backend/tests on sys.path.
TESTS_LOOSE_ALLOWED = frozenset(
    {
        'conftest.py',
        '__init__.py',
        'shard_manifest.py',
        'app_plan.py',
        'library_plan.py',
        'plan_worlds.py',
        '.test_durations',  # 00-layout-standards.md: the pytest-split timings sit under tests/
        '.env.test.example',  # move-map: keep (a file name)
        *GUIDES,
    }
)

_KEBAB = re.compile(r'[a-z0-9]+(-[a-z0-9]+)*')
_SNAKE = re.compile(r'[a-z0-9]+(_[a-z0-9]+)*')
_PY_NAME = re.compile(r'_{0,2}[a-z0-9]+(_[a-z0-9]+)*_{0,2}')
_CAMEL_DIR = re.compile(r'[a-z][a-zA-Z0-9]*')
#: Vitest loads a default mock only from this folder beside the mocked module
#: (https://vitest.dev/guide/mocking/modules), so it sits beside the domain folders.
FRONTEND_MOCK_DIR = '__mocks__'
_SCRIPT_SUFFIXES = ('.sh', '.py')


def _under(path: str, prefix: str) -> str | None:
    """The part of ``path`` below ``prefix/``, or None."""
    head = prefix + '/'
    return path[len(head) :] if path.startswith(head) else None


def _top_entries(paths: list[str], prefix: str) -> dict[str, bool]:
    """Entries directly under ``prefix`` mapped to ``is_directory``."""
    entries: dict[str, bool] = {}
    for path in paths:
        rest = _under(path, prefix)
        if rest is None:
            continue
        name, sep, _ = rest.partition('/')
        entries[name] = entries.get(name, False) or bool(sep)
    return entries


def _top_level_check(
    paths: list[str],
    prefix: str,
    *,
    dirs: frozenset[str],
    files: frozenset[str],
    patterns: tuple[re.Pattern[str], ...] = (),
) -> dict[str, int]:
    found: dict[str, int] = {}
    for name, is_dir in _top_entries(paths, prefix).items():
        allowed = (
            name in dirs if is_dir else name in files or any(p.fullmatch(name) for p in patterns)
        )
        if not allowed:
            found[f'{prefix}/{name}'] = 1
    return found


def _flat_files(
    paths: list[str], layers: tuple[str, ...], allowed: frozenset[str]
) -> dict[str, int]:
    """Files sitting directly in a layer folder that are not in ``allowed``."""
    found: dict[str, int] = {}
    for layer in layers:
        for name, is_dir in _top_entries(paths, layer).items():
            if not is_dir and name not in allowed:
                found[f'{layer}/{name}'] = 1
    return found


def rule_root(paths: list[str]) -> dict[str, int]:
    """Root entries that are not in the D1 allowlist."""
    names = {p.partition('/')[0] for p in paths}
    return {name: 1 for name in names if name not in ROOT_ALLOWED}


def rule_scripts(paths: list[str]) -> dict[str, int]:
    """Loose files at the top of ``scripts/`` and script names in a third or mixed style."""
    found = {
        f'scripts/{name}': 1
        for name, is_dir in _top_entries(paths, 'scripts').items()
        if not is_dir and name not in GUIDES
    }
    package_dirs = {p.rpartition('/')[0] for p in paths if p.endswith('/__init__.py')}
    for path in paths:
        if not path.startswith('scripts/') or not path.endswith(_SCRIPT_SUFFIXES):
            continue
        stem = path.rpartition('/')[2].rpartition('.')[0]
        importable = path.endswith('.py') and path.rpartition('/')[0] in package_dirs
        bare = stem.strip('_')
        ok = (
            _SNAKE.fullmatch(bare)
            if importable
            else (_KEBAB.fullmatch(bare) or _SNAKE.fullmatch(bare))
        )
        if not ok:
            found[path] = 1
    return found


def rule_backend(paths: list[str]) -> dict[str, int]:
    """Flat modules, missing package markers, bad names and stray entries (L1 rules 1, 4, 7)."""
    found = _flat_files(paths, BACKEND_DOMAIN_LAYERS, BACKEND_LAYER_FILES)
    for layer in BACKEND_DOMAIN_LAYERS:
        for name, is_dir in _top_entries(paths, layer).items():
            if is_dir and f'{layer}/{name}/__init__.py' not in set(paths):
                found[f'{layer}/{name}'] = 1
    found.update(
        _top_level_check(
            paths,
            'backend/app',
            dirs=frozenset(n for n in BACKEND_APP_ALLOWED if not n.endswith(('.py', '.md'))),
            files=frozenset(n for n in BACKEND_APP_ALLOWED if n.endswith(('.py', '.md'))),
        )
    )
    found.update(
        _top_level_check(
            paths,
            'backend',
            dirs=BACKEND_TOP_DIRS,
            files=BACKEND_TOP_FILES,
            patterns=BACKEND_TOP_PATTERNS,
        )
    )
    for path in paths:
        rest = _under(path, 'backend/app')
        if rest is None or not path.endswith('.py'):
            continue
        parts = rest.split('/')
        for i, part in enumerate(parts):
            stem = part[:-3] if i == len(parts) - 1 else part
            if not _PY_NAME.fullmatch(stem):
                found['/'.join(['backend/app', *parts[: i + 1]])] = 1
                break
    return found


def _is_seam_file(path: str) -> bool:
    """A contract C20 module (``axios.ts``) or one of its tests (``axios.retry.test.ts``)."""
    layer, _, name = path.rpartition('/')
    return any(
        name == f'{stem}.ts' or (name.startswith(f'{stem}.') and name.endswith('.test.ts'))
        for stem in FRONTEND_SEAM_MODULES.get(layer, ())
    )


def rule_frontend(paths: list[str]) -> dict[str, int]:
    """Flat files, non-camelCase domain folders and stray entries (L2 rules 1, 2, 6)."""
    found = {
        path: count
        for path, count in _flat_files(paths, FRONTEND_DOMAIN_LAYERS, FRONTEND_LAYER_FILES).items()
        if not _is_seam_file(path)
    }
    for layer in FRONTEND_DOMAIN_LAYERS:
        for name, is_dir in _top_entries(paths, layer).items():
            if is_dir and name != FRONTEND_MOCK_DIR and not _CAMEL_DIR.fullmatch(name):
                found[f'{layer}/{name}'] = 1
    for name, is_dir in _top_entries(paths, 'frontend/src').items():
        allowed = (
            name in FRONTEND_SRC_DIRS
            if is_dir
            else (name in FRONTEND_SRC_FILES or name.endswith('.d.ts'))
        )
        if not allowed:
            found[f'frontend/src/{name}'] = 1
    found.update(
        _top_level_check(
            paths,
            'frontend',
            dirs=FRONTEND_TOP_DIRS,
            files=FRONTEND_TOP_FILES,
            patterns=FRONTEND_TOP_PATTERNS,
        )
    )
    return found


def rule_tests(paths: list[str]) -> dict[str, int]:
    """Loose files at the top of ``backend/tests/unit`` and ``backend/tests`` (L4 rules 1, 2)."""
    found: dict[str, int] = {}
    for prefix in ('backend/tests/unit', 'backend/tests'):
        for name, is_dir in _top_entries(paths, prefix).items():
            if not is_dir and name not in TESTS_LOOSE_ALLOWED:
                found[f'{prefix}/{name}'] = 1
    return found


RULES: dict[str, Callable[[list[str]], dict[str, int]]] = {
    'root': rule_root,
    'scripts': rule_scripts,
    'backend': rule_backend,
    'frontend': rule_frontend,
    'tests': rule_tests,
}
HEADINGS = {
    'root': 'Root entries outside the D1 allowlist (00-structural-decisions.md D1):',
    'scripts': 'scripts/ layout violations (00-layout-standards.md L3 rules 1-2):',
    'backend': 'backend layout violations (00-layout-standards.md L1 rules 1, 4, 7):',
    'frontend': 'frontend layout violations (00-layout-standards.md L2 rules 1, 2, 6):',
    'tests': 'test layout violations (00-layout-standards.md L4 rules 1-2):',
}


def main(argv: list[str] | None = None) -> int:
    """Run one layout rule and ratchet it against its baseline."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--rule', required=True, choices=sorted(RULES))
    parser.add_argument('--root', type=Path, default=REPO_ROOT, help='repository root')
    parser.add_argument('--baseline', type=Path, default=None, help='baseline file')
    parser.add_argument('--tighten', action='store_true', help='drop stale baseline lines')
    _baseline.add_baseline_args(parser)
    args = _baseline.parse_guard_args(parser, argv)
    try:
        baseline_path = args.baseline or (
            args.root / 'scripts' / 'guards' / 'baselines' / f'layout_{args.rule}.txt'
        )
        findings = RULES[args.rule](tracked_files(args.root))
        allowlist = _baseline.load_allowlist(
            args.root / 'scripts' / 'guards' / 'allowlists' / f'layout_{args.rule}.txt'
        )
        if args.write_baseline:
            return _baseline.run_write_baseline(args, baseline_path, findings)
        baseline = _baseline.load_baseline(args, baseline_path)
    except (_baseline.ScanError, ValueError) as exc:
        sys.stderr.write(f'error: {exc}\n')
        return 2
    return _baseline.finish_ratchet(
        args,
        baseline_path,
        findings,
        baseline,
        unit='entry',
        heading=HEADINGS[args.rule],
        ok_message=f'layout ({args.rule}): ok, {len(findings)} baselined entries',
        allowlist=allowlist,
    )


if __name__ == '__main__':
    sys.exit(main())
