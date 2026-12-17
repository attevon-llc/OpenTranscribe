#!/usr/bin/env python3
"""A comment that cites a repo file cites one that exists (ratchet, baselined).

Ported from the shared standards kit (``engineering-standards/templates/guards/check_cited_paths.py``)
with this repo's baseline module in place of the kit's.

A comment such as "see docs/design/plan.md" goes stale when the document is renamed or removed, and
then points a reader at nothing. This reads the comment text of Rust, TypeScript, JavaScript, Svelte,
Python, shell, YAML and TOML files and fails on a cited path that starts with one of the configured
top-level directories and is not a tracked file, looked up from the repo root and from every
directory above the citing file. Globs, ``<placeholders>`` and URLs are not paths and are skipped.

Config (``scripts/guards/guards.toml``)::

    [cited_paths]
    roots = ["docs", "scripts"]          # top-level directories whose files may be cited
    out_of_scope = ["docs/archive/"]     # cited paths under these prefixes are not checked

Findings (value: missing citations in the file) live in ``baselines/cited_paths.txt`` and can only
shrink; the goal is an empty baseline.

Usage::

    check_cited_paths.py [--root DIR] [--baseline FILE] [--tighten] [--empty]
    check_cited_paths.py --write-baseline --reason TEXT [--force]
"""

from __future__ import annotations

import re
import subprocess
import sys
import tokenize
import tomllib
from io import StringIO
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _baseline as bl

_HERE = Path(__file__).resolve().parent

SOURCE = re.compile(r'\.(rs|ts|mjs|js|svelte|py|sh|ya?ml|toml)$')
COMMENT = re.compile(r'(?://[/!]?|#|<!--|/\*|\*)\s*(.*)')
DEFAULT_ROOTS = ['docs', 'scripts']
EXTENSIONS = 'py|sh|md|mdx|mjs|yml|yaml|json|toml|ts|js|svelte|rs|txt|csv|tsv'


def citation_pattern(roots: list[str]) -> re.Pattern[str]:
    """The regex that finds a cited path under one of ``roots``."""
    alternatives = '|'.join(map(re.escape, roots))
    return re.compile(
        rf'(?<![\w/.\-:~<>{{}}$*])((?:{alternatives})/[\w./\-]*[\w\-]\.(?:{EXTENSIONS}))\b'
    )


def comment_text(line: str) -> str | None:
    """The comment part of a source line, or None when the line has none."""
    stripped = line.strip()
    if stripped.startswith(('//', '#', '*', '/*', '<!--')):
        m = COMMENT.match(stripped)
        return m.group(1) if m else None
    for marker in (' // ', ' # '):
        if marker in line:
            return line.split(marker, 1)[1]
    return None


def comments_of(rel: str, text: str) -> list[str]:
    """The comment texts of a file.

    Python is read with ``tokenize``, so a ``#`` inside a string literal is not a comment; a
    file that does not tokenize falls back to the line rule.
    """
    if rel.endswith('.py'):
        try:
            return [
                tok.string.lstrip('#').strip()
                for tok in tokenize.generate_tokens(StringIO(text).readline)
                if tok.type == tokenize.COMMENT
            ]
        except (tokenize.TokenError, SyntaxError):
            pass
    return [c for c in map(comment_text, text.splitlines()) if c]


def cited_exists(exists: set[str], rel: str, cited: str) -> bool:
    """True when ``cited`` is tracked, from the root or from a directory above ``rel``."""
    bases = ['', *(f'{p}/' for p in map(str, Path(rel).parents) if p != '.')]
    return any(f'{b}{cited}' in exists for b in bases)


def load_config(root: Path) -> dict[str, Any]:
    """The ``[cited_paths]`` table of ``guards.toml`` (empty when the file or table is absent)."""
    path = root / 'scripts' / 'guards' / 'guards.toml'
    if not path.is_file():
        return {}
    try:
        table = tomllib.loads(path.read_text(encoding='utf-8')).get('cited_paths', {})
    except (OSError, ValueError) as exc:
        msg = f'{path} is unreadable: {exc}'
        raise bl.ScanError(msg) from exc
    return table if isinstance(table, dict) else {}


def tracked_files(root: Path) -> list[str]:
    """Tracked paths that exist on disk; a failing ``git ls-files`` is a ``ScanError``."""
    out = subprocess.run(
        ['git', '-C', str(root), 'ls-files', '-z'], capture_output=True, check=False
    )
    if out.returncode != 0:
        msg = f'git ls-files failed in {root}: {out.stderr.decode(errors="replace").strip()}'
        raise bl.ScanError(msg)
    names = out.stdout.decode('utf-8', 'surrogateescape').split('\0')
    return [p for p in names if p and (root / p).is_file()]


def scan(root: Path) -> dict[str, int]:
    """Missing citations per tracked source file. An unreadable file raises ``ScanError``."""
    table = load_config(root)
    citation = citation_pattern(table.get('roots', DEFAULT_ROOTS))
    skip = tuple(table.get('out_of_scope', []))
    files = tracked_files(root)
    exists = set(files)
    found: dict[str, int] = {}
    for rel in files:
        if not SOURCE.search(rel):
            continue
        try:
            text = (root / rel).read_text(encoding='utf-8')
        except UnicodeDecodeError:
            continue
        except OSError as exc:
            msg = f'cannot read {rel}: {exc}'
            raise bl.ScanError(msg) from exc
        hits = 0
        for comment in comments_of(rel, text):
            hits += sum(
                1
                for cited in citation.findall(comment)
                if not cited_exists(exists, rel, cited) and not cited.startswith(skip)
            )
        if hits:
            found[rel] = hits
    return found


def main(argv: list[str] | None = None) -> int:
    """Command-line entry; returns the process exit code."""
    return bl.run_scan_guard(
        argv,
        doc=__doc__ or '',
        here=_HERE,
        marker='scripts/guards/_baseline.py',
        baseline_name='cited_paths.txt',
        scan=scan,
        unit='missing citation(s)',
        heading='ERROR: a comment cites a repo file that does not exist (fix the comment)',
        ok_message=lambda f: (
            f'cited paths: {sum(f.values())} missing citation(s) in {len(f)} file(s), none over the baseline'
        ),
    )


if __name__ == '__main__':
    sys.exit(main())
