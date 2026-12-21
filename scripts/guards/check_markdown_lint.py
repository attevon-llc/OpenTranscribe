#!/usr/bin/env python3
"""Ratchet guard: markdownlint findings in the tracked Markdown may not grow.

Markdown is the one source language that had no check at all (578 tracked files: the published
docs site, design plans, per-package CLAUDE.md files). ``markdownlint-cli2`` (the pinned release the
``guard-markdown`` hook installs) runs here with a narrow rule set, ``.markdownlint-cli2.jsonc``,
that holds only rules whose violation is a rendering or navigation defect: unlabelled code fences
(``MD040``), several H1s in one file (``MD025``), a heading with no space after ``#`` (``MD018``),
spaces inside emphasis or code spans (``MD037``, ``MD038``), table rows with the wrong pipe or
column count (``MD055``, ``MD056``), links to a heading that does not exist (``MD051``) and empty
or undefined links (``MD042``, ``MD052``). Blank-line and line-length style is deliberately left
out: it is 5,000 findings of taste, not defects.

Findings are counted per ``path::RULE`` and compared with ``baselines/markdown_lint.txt``; the
counts may only shrink. Files the repo does not own (vendored sources, verbatim upstream copies) are
excluded in the config. A missing ``markdownlint-cli2``, a version other than the pin, or output
that is not a finding exits 2: never a silent pass.

Every enabled rule reads one document at a time, so inside a commit hook a file that was clean
under the same content, config, guard and tool is not linted again (``_verdict_cache.py`` says when
the cache is off). A file with findings is never cached.

Usage::

    check_markdown_lint.py [--root DIR] [--baseline FILE]
    check_markdown_lint.py --tighten
    check_markdown_lint.py --write-baseline --reason TEXT [--force]
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from collections import Counter
from functools import partial
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _baseline as bl
import _verdict_cache

_HERE = Path(__file__).resolve()
_CACHE = 'markdown'
#: Config keys and file types that make the tool load code this guard cannot hash.
_LOADS_CODE = ('extends', 'customRules', 'markdownItPlugins', 'modulePaths', 'outputFormatters')
_SUMMARY = re.compile(r'^Summary: (\d+) (?:issue|error)', re.MULTILINE)
TOOL = 'markdownlint-cli2'
#: The release the hook installs; the guard refuses any other so a newer rule set cannot move counts.
PINNED = '0.24.2'
_FINDING = re.compile(r'^(?P<path>[^:\n]+\.md):\d+(?::\d+)? (?:error|warning) (?P<rule>MD\d+)/')
_VERSION = re.compile(r'markdownlint-cli2 v(?P<v>\d+\.\d+\.\d+)')


def banner(tool: str) -> str:
    """The first line ``markdownlint-cli2`` prints: its version and its rule library's, or ''."""
    proc = subprocess.run(  # nosec B603 -- fixed argv
        [tool, '--help'], capture_output=True, text=True, check=False
    )
    lines = (proc.stdout + proc.stderr).splitlines()
    return next((line for line in lines if _VERSION.search(line)), '')


def tool_version(tool: str) -> str:
    """Return the version ``markdownlint-cli2`` reports, or ''."""
    match = _VERSION.search(banner(tool))
    return match['v'] if match else ''


def parse(output: str) -> dict[str, int]:
    """Count ``path::RULE`` findings in markdownlint-cli2's default text output."""
    counts: Counter[str] = Counter()
    for line in output.splitlines():
        match = _FINDING.match(line)
        if match:
            counts[f'{match["path"]}::{match["rule"]}'] += 1
    return dict(counts)


def cache_stamp(root: Path, files: list[str], tool: str) -> str | None:
    """Everything besides a file's content that decides its findings; None means do not cache.

    markdownlint-cli2 takes config from ``.markdownlint*`` files of the root and of every folder
    of a linted file (https://github.com/DavidAnson/markdownlint-cli2#configuration).
    """
    folders = {root}
    for name in files:
        folders.update(root / parent for parent in Path(name).parents)
    program = Path(shutil.which(tool) or tool).resolve()
    parts: list[bytes | str] = [str(program), program.read_bytes(), banner(tool)]
    parts.append(_verdict_cache.LOADED_CODE)
    parts += environment_parts(root, program)
    for folder in sorted(folders):
        for config in sorted(folder.glob('.markdownlint*')):
            text = config.read_bytes()
            if config.suffix in ('.cjs', '.mjs') or any(k.encode() in text for k in _LOADS_CODE):
                return None
            parts += [config.relative_to(root).as_posix(), text]
    return _verdict_cache.digest(*parts)


def environment_parts(root: Path, program: Path) -> list[bytes | str]:
    """Node, the installed packages beside the tool and the root ``package.json``.

    pre-commit's node environment installs with ``npm install -g``, which writes no lock file, so
    the manifests of the installed tree stand for one; a lock file that is there is read too.
    """
    node = shutil.which('node')
    version = ''
    if node is not None:
        version = subprocess.run(
            [node, '--version'], capture_output=True, text=True, check=False
        ).stdout
    parts: list[bytes | str] = [version]
    package = program.parent
    modules = package.parent
    files = [root / 'package.json']
    if modules.name == 'node_modules':
        files += sorted(package.rglob('package.json'))
        files += [modules / '.package-lock.json', modules.parent / 'package-lock.json']
    for path in files:
        if path.is_file():
            parts += [str(path), path.read_bytes()]
    return parts


def _content_digest(root: Path, name: str) -> str | None:
    try:
        return _verdict_cache.digest((root / name).read_bytes())
    except OSError:
        return None


def lint(root: Path, tool: str, files: list[str]) -> tuple[dict[str, int], bool]:
    """Run the tool over ``files``: the keyed counts, and whether they account for its summary."""
    proc = subprocess.run(  # nosec B603 -- fixed argv
        [tool, '--no-globs', *files], cwd=root, capture_output=True, text=True, check=False
    )
    if proc.returncode not in (0, 1):
        msg = (
            f'{tool} failed (exit {proc.returncode}): {(proc.stderr or proc.stdout).strip()[-400:]}'
        )
        raise bl.ScanError(msg)
    findings = parse(proc.stdout + proc.stderr)
    if proc.returncode == 1 and not findings:
        msg = f'{tool} reported failure but no finding was readable: {proc.stderr.strip()[-400:]}'
        raise bl.ScanError(msg)
    summary = _SUMMARY.search(proc.stdout + proc.stderr)
    complete = (
        summary is not None
        and int(summary[1]) == sum(findings.values())
        and {key.rsplit('::', 1)[0] for key in findings} <= set(files)
    )
    return findings, complete


def scan(root: Path, tool: str = TOOL, *, cache: bool = False) -> dict[str, int]:
    """Lint the tracked Markdown and return the keyed finding counts.

    With ``cache`` a file already linted clean, unchanged since, is left out.
    """
    if shutil.which(tool) is None:
        msg = f'{tool} is not on PATH (the guard-markdown pre-commit hook installs {PINNED})'
        raise bl.ScanError(msg)
    found = tool_version(tool)
    if found != PINNED:
        msg = f'{tool} {PINNED} required, got {found!r}'
        raise bl.ScanError(msg)
    tracked = subprocess.run(  # nosec B603 B607 -- fixed argv
        ['git', 'ls-files', '-z', '*.md'], cwd=root, capture_output=True, text=True, check=True
    ).stdout.split('\0')
    files = [f for f in tracked if f]
    if not files:
        msg = f'no tracked Markdown under {root}'
        raise bl.ScanError(msg)
    stamp = cache_stamp(root, files, tool) if cache else None
    if stamp is None:
        return lint(root, tool, files)[0]
    old = _verdict_cache.load(root, _CACHE, stamp)
    digests = {name: _content_digest(root, name) for name in files}
    clean = {n: d for n, d in digests.items() if d is not None and old.get(n) == d}
    changed = [name for name in files if name not in clean]
    if not changed:
        return {}
    findings, complete = lint(root, tool, changed)
    if complete:
        dirty = {key.rsplit('::', 1)[0] for key in findings}
        for name in changed:
            # A file edited while it was linted has no verdict for either content.
            before = digests[name]
            if name not in dirty and before is not None and before == _content_digest(root, name):
                clean[name] = before
        _verdict_cache.save(root, _CACHE, stamp, dict(clean))
    return findings


def main(argv: list[str] | None = None) -> int:
    """Run the guard and return its exit code (0 clean, 1 findings, 2 unusable input)."""
    return bl.run_scan_guard(
        argv,
        doc=__doc__ or '',
        here=_HERE,
        marker='.markdownlint-cli2.jsonc',
        baseline_name='markdown_lint.txt',
        scan=partial(scan, cache=_verdict_cache.enabled()),
        unit='markdown finding(s)',
        heading='markdownlint findings beyond the baseline (fix the Markdown, do not baseline):',
        ok_message=lambda f: f'markdown: {sum(f.values())} findings, all in the baseline',
        catch=(subprocess.CalledProcessError,),
    )


if __name__ == '__main__':
    sys.exit(main())
