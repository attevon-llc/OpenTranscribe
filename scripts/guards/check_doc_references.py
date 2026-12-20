#!/usr/bin/env python3
"""Fail when a living doc names a repo path, module, root file or CLI command that does not exist.

Scans every CLAUDE.md, docs-site/docs/**, docs/*.md (not docs/design/**, which
are historical plans), README* and CONTRIBUTING* for backtick-quoted or bare
repo-rooted paths (backend/..., frontend/src/..., engine/..., deploy/..., nginx/...,
security/..., scripts/..., docs-site/..., $lib/..., $components/..., $stores/...), for
dotted ``app.x.y`` module paths, for backticked root file names (``docker-compose*.yml``,
``*.sh``), and for ``./opentr.sh <sub>`` / ``./opentranscribe.sh <sub>`` whose ``<sub>`` is not
an arm of that script's command dispatcher, and checks each resolves.

Intentional mentions of removed things go in scripts/guards/allowlists/doc_references.txt as
``<doc>::<reference>  # reason``. Everything else the guard finds is a ratchet in
baselines/doc_references.txt, keyed ``<doc>::<reference>``; it only shrinks (DOC-1a and DOC-1b,
then DOC-3a to DOC-3c empty it).

Usage: check_doc_references.py [--selftest] [--tighten] [--empty] [--baseline FILE]
       check_doc_references.py --write-baseline --reason TEXT [--force]

``--empty`` ignores the baseline (the allowlist still applies) and prints every finding.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _baseline as bl

ROOT = Path(__file__).resolve().parents[2]
ALLOWLIST = ROOT / 'scripts/guards/allowlists/doc_references.txt'
BASELINE = ROOT / 'scripts/guards/baselines/doc_references.txt'
ALIASES = {
    '$lib/': 'frontend/src/lib/',
    '$components/': 'frontend/src/components/',
    '$stores/': 'frontend/src/stores/',
}
PATH_RE = re.compile(
    r'(?<![\w./-])((?:app|backend|frontend/src|frontend/static|engine|deploy|nginx|security|scripts|docs-site|docs|\$lib|\$components|\$stores)'
    r'/[\w.@\-/\$]*[\w])(?![\w*<{])'
)
MODULE_RE = re.compile(r'(?<![\w./])(app(?:\.[a-z_][a-z0-9_]*){2,})(?![\w(])')
SKIP_PREFIXES = ('docs/design/',)
# A root file a doc names in backticks: a compose file or a shell script, by bare name.
ROOT_FILE_RE = re.compile(r'`((?:docker-compose[\w.-]*\.ya?ml)|(?:[\w-]+\.sh))`')
# The two commands whose subcommands docs spell out, and the dispatcher that defines them.
COMMAND_RE = re.compile(r'(?<![\w/])\./(opentr|opentranscribe)\.sh[ \t]+([a-z][a-z0-9_-]*)')
_DISPATCH_START = re.compile(r'^(\s*)case "\$\{?(?:1(?::-[^}]*)?|command)\}?" in\s*$')
#: A CLI whose command table lives in a sourced module (opentr.sh dispatches from a function).
_DISPATCHERS = {'opentr.sh': 'scripts/cli/opentr-dispatch.sh'}
_DISPATCH_ARM = re.compile(
    r'^([ \t]+)([A-Za-z0-9_*-]+(?:\s*\|\s*[A-Za-z0-9_*-]+)*)\)'
)  # shfmt: `a | b)`


def doc_files() -> list[str]:
    """List tracked documentation files to scan for stale references."""
    out = subprocess.run(
        ['git', 'ls-files'], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout
    files = []
    for f in out.splitlines():
        name = Path(f).name
        if f.startswith(SKIP_PREFIXES) or not (ROOT / f).is_file():
            continue
        if (
            name == 'CLAUDE.md'
            or (f.startswith('docs-site/docs/') and f.endswith(('.md', '.mdx')))
            or (f.startswith('docs/') and f.count('/') == 1 and f.endswith('.md'))
            or (name.startswith(('README', 'CONTRIBUTING')) and f.endswith('.md'))
        ):
            files.append(f)
    return files


def resolves(ref: str) -> bool:
    """Return True when a repo path (or ``path.symbol``) reference exists."""
    if _resolves(ref):
        return True
    # path.symbol notation, e.g. app/utils/url_validation.is_safe_url or $stores/websocket.addNotification
    head, _, tail = ref.rpartition('.')
    return bool(head) and tail.isidentifier() and '/' in head and _resolves(head)


def _resolves(ref: str) -> bool:
    for alias, real in ALIASES.items():
        if ref.startswith(alias):
            ref = real + ref[len(alias) :]
    ref = ref.rstrip('/.')
    if any(c in ref for c in '*<>{}') or '...' in ref:
        return True
    # follow_symlinks=False: a reference to a symlink is resolved by the link being there.
    # backend/venv/bin/python IS a link (to the host's interpreter), and where that target is
    # absent (the gate's backend image) following it called every venv reference stale.
    if any(
        (ROOT / base / (ref + ext)).exists(follow_symlinks=False)
        for base in ('', 'frontend', 'docs-site', 'backend')
        for ext in ('', '.py')
    ):
        return True
    if subprocess.run(['git', 'check-ignore', '-q', ref], cwd=ROOT).returncode == 0:
        return True  # generated or local-only (test certs, venvs, .env files)
    if ref.endswith(('_', '-')):  # prefix of a glob such as test_lan_*
        return True
    # extensionless frontend imports ($lib/foo -> foo.ts/.js/.svelte/index.*)
    if ref.startswith('frontend/src/'):
        for ext in ('.ts', '.js', '.svelte', '.css', '.json', '/index.ts', '/index.js'):
            if (ROOT / (ref + ext)).exists():
                return True
    return False


def module_resolves(mod: str) -> bool:
    """Return True when a dotted backend module name maps to a file or package."""
    base = ROOT / 'backend' / mod.replace('.', '/')
    return base.with_suffix('.py').exists() or (base / '__init__.py').exists() or base.is_dir()


#: The offline package ships its own ``opentr.sh`` and helper files under other names; the
#: ``offline-*`` docs pages name them as the package lays them out.
OFFLINE_DOC_PREFIX = 'docs-site/docs/installation/offline-'
OFFLINE_WRAPPER = 'scripts/ops/opentr-offline.sh'
OFFLINE_PACKAGE_FILES = {
    'uninstall.sh': 'scripts/ops/uninstall-offline-package.sh',
    'scripts/common.sh': 'scripts/lib/offline-common.sh',
}


def subcommands(script: str) -> set[str]:
    """The arms of ``script``'s command dispatcher: the final ``case "$1" in`` at the least depth.

    A script listed in ``_DISPATCHERS`` keeps that case in a module it sources.
    """
    lines = (ROOT / _DISPATCHERS.get(script, script)).read_text(encoding='utf-8').splitlines()
    starts = [(i, m.group(1)) for i, ln in enumerate(lines) if (m := _DISPATCH_START.match(ln))]
    if not starts:
        msg = f'no command dispatcher found in {script}'
        raise bl.ScanError(msg)
    depth = min(len(case_indent) for _, case_indent in starts)
    start, case_indent = [(i, ci) for i, ci in starts if len(ci) == depth][-1]
    arms: set[str] = set()
    indent: str | None = (
        None  # the indentation of the first arm; deeper `x)` lines are nested cases
    )
    for ln in lines[start + 1 :]:
        if ln.startswith(case_indent + 'esac'):
            break
        if (m := _DISPATCH_ARM.match(ln)) and indent in (None, m.group(1)):
            indent = m.group(1)
            arms.update(a.strip() for a in m.group(2).split('|') if a.strip() != '*')
    if not arms:
        msg = f'no command arms found in {script}'
        raise bl.ScanError(msg)
    return arms


_SUBCOMMANDS: dict[str, set[str]] = {}


def _command_known(script: str, sub: str, offline: bool = False) -> bool:
    key = f'{script}@offline' if offline and script == 'opentr' else script
    if key not in _SUBCOMMANDS:
        _SUBCOMMANDS[key] = subcommands(
            OFFLINE_WRAPPER if key.endswith('@offline') else f'{script}.sh'
        )
    return sub in _SUBCOMMANDS[key]


def _root_file_exists(name: str) -> bool:
    out = subprocess.run(
        ['git', 'ls-files', name, f'**/{name}'],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return bool(out.strip())


def _commands(text: str) -> list[tuple[str, str]]:
    """``(script, subcommand)`` named in a fenced block or an inline code span; prose is ignored."""
    found: list[tuple[str, str]] = []
    fenced = False
    for line in text.splitlines():
        if line.strip().startswith(('```', '~~~')):
            fenced = not fenced
            continue
        spans = [line] if fenced else re.findall(r'`([^`]*)`', line)
        found += [(m[1], m[2]) for span in spans for m in COMMAND_RE.finditer(span)]
    return found


def _package_file_ok(ref: str) -> bool:
    return ref in OFFLINE_PACKAGE_FILES and (ROOT / OFFLINE_PACKAGE_FILES[ref]).is_file()


_BRACE_RE = re.compile(r'([\w./$@-]*)\{([^{}\s]+)\}([\w./$@-]*)')


def expand_braces(text: str) -> str:
    """Spell out each ``prefix{a,b}suffix`` list as separate paths, so each one is checked.

    A brace group with no comma (``{name}``) is a placeholder and stays as it is.
    """

    def spell(match: re.Match[str]) -> str:
        head, body, tail = match.groups()
        if ',' not in body:
            return match.group(0)
        return ' '.join(f'{head}{part}{tail}' for part in body.split(','))

    return _BRACE_RE.sub(spell, text)


def find_stale(text: str, offline: bool = False) -> list[str]:
    """Return the path and module references in ``text`` that no longer exist.

    ``offline`` reads an offline-package page: ``opentr.sh`` is the package's own wrapper and
    the package's file names map to their sources (``OFFLINE_PACKAGE_FILES``).
    """
    text = expand_braces(text)
    stale = [
        m.group(1)
        for m in PATH_RE.finditer(text)
        if not resolves(m.group(1)) and not (offline and _package_file_ok(m.group(1)))
    ]
    stale.extend(
        m.group(1)
        for m in MODULE_RE.finditer(text)
        if not module_resolves(m.group(1)) and not module_resolves(m.group(1).rsplit('.', 1)[0])
    )
    stale.extend(
        m.group(1)
        for m in ROOT_FILE_RE.finditer(text)
        if not _root_file_exists(m.group(1)) and not (offline and _package_file_ok(m.group(1)))
    )
    stale.extend(
        f'./{script}.sh {sub}'
        for script, sub in _commands(text)
        if not _command_known(script, sub, offline)
    )
    return stale


def load_allowlist() -> set[str]:
    """Load references that are allowed to dangle, ignoring comments."""
    if not ALLOWLIST.exists():
        return set()
    return {
        ln.split('#')[0].strip()
        for ln in ALLOWLIST.read_text().splitlines()
        if ln.split('#')[0].strip()
    }


def selftest() -> int:
    """Check that the matcher flags a missing reference and accepts a real one.

    Returns:
        0 when the matcher behaves, 1 otherwise.
    """
    ok = find_stale('see `backend/app/no_such_module_xyz.py` here') == [
        'backend/app/no_such_module_xyz.py'
    ]
    ok &= find_stale('`backend/app/main.py`') == []
    ok &= find_stale('import app.services.no_such_zzz.thing') == ['app.services.no_such_zzz.thing']
    ok &= find_stale('`engine/no_such_dir_zzz/x.rs`') == ['engine/no_such_dir_zzz/x.rs']
    ok &= find_stale('`docker-compose.no-such-zzz.yml`') == ['docker-compose.no-such-zzz.yml']
    ok &= find_stale('run `./opentr.sh no-such-sub-zzz` now') == ['./opentr.sh no-such-sub-zzz']
    ok &= find_stale('prose ./opentr.sh for the stack') == []
    ok &= find_stale('```bash\n./opentr.sh no-such-sub-zzz\n```') == ['./opentr.sh no-such-sub-zzz']
    ok &= find_stale('run `./opentr.sh start dev`') == []
    ok &= find_stale('`backend/app/{main,no_such_zzz}.py`') == ['backend/app/no_such_zzz.py']
    print('selftest', 'ok' if ok else 'FAILED')
    return 0 if ok else 1


def scan() -> dict[str, int]:
    """Findings keyed ``<doc>::<reference>`` (value 1), allowlisted mentions left out."""
    allow = load_allowlist()
    found: dict[str, int] = {}
    for f in doc_files():
        offline = f.startswith(OFFLINE_DOC_PREFIX)
        for ref in sorted(set(find_stale((ROOT / f).read_text(errors='replace'), offline))):
            if f'{f}::{ref}' not in allow:
                found[f'{f}::{ref}'] = 1
    return found


def main(argv: list[str] | None = None) -> int:
    """Scan docs for stale references; return non-zero when any are not allowlisted."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--selftest', action='store_true')
    parser.add_argument('--baseline', type=Path, default=BASELINE)
    parser.add_argument('--tighten', action='store_true', help='lower values / drop stale entries')
    bl.add_baseline_args(parser)
    args = bl.parse_guard_args(parser, sys.argv[1:] if argv is None else argv)
    if args.selftest:
        return selftest()
    try:
        found = scan()
        if args.write_baseline:
            return bl.run_write_baseline(args, args.baseline, found)
        baseline = bl.load_baseline(args, args.baseline)
    except (bl.ScanError, ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    return bl.finish_ratchet(
        args,
        args.baseline,
        found,
        baseline,
        unit='stale doc reference(s)',
        heading='docs name a path, module, file or command that does not exist:',
        ok_message=f'doc references ratchet ok: {len(found)} baselined',
    )


if __name__ == '__main__':
    sys.exit(main())
