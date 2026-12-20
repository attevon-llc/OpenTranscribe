#!/usr/bin/env python3
"""Generate the script index in ``scripts/README.md`` from each script's own header.

The index sits between ``<!-- BEGIN GENERATED -->`` and ``<!-- END GENERATED -->`` and lists the
tracked ``.sh`` and ``.py`` files, and extensionless files with a ``python3`` or ``bash`` shebang, one level below ``scripts/<group>/`` (``lib/`` and ``cli/`` are
sourced helpers and are not listed; names starting with ``_`` are private). The description is the
first sentence of the module docstring (Python) or of the first comment block (shell), so a script
is documented where it is written and the index cannot drift from it.

    generate-scripts-index.py            rewrite the block in place
    generate-scripts-index.py --check    exit 1 when the block is out of date (the hook)
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'guards'))
import _baseline
from check_file_size import tracked_files

REPO_ROOT = Path(__file__).resolve().parents[2]
README = REPO_ROOT / 'scripts' / 'README.md'
BEGIN = '<!-- BEGIN GENERATED -->'
END = '<!-- END GENERATED -->'
SKIPPED_GROUPS = frozenset({'lib', 'cli'})
SHEBANG = re.compile(r'^#!\s*(?:/usr/bin/env\s+)?\S*(?:python3|bash)\b')
NO_HEADER = '(no header comment: add one)'
_NOISE = re.compile(r'^(#!|#\s*(-\*-|shellcheck|shfmt|vim:|=+$|-+$|\*+$))')


def _is_script(root: Path, path: str) -> bool:
    """A ``.sh`` or ``.py`` file, or an extensionless file whose first line is a python3 or bash shebang."""
    name = path.rsplit('/', 1)[-1]
    if name.endswith(('.sh', '.py')):
        return True
    if '.' in name:
        return False
    try:
        with (root / path).open(encoding='utf-8') as handle:
            return bool(SHEBANG.match(handle.readline()))
    except (OSError, UnicodeDecodeError):
        return False


def tracked_scripts(root: Path) -> dict[str, list[str]]:
    """Group -> sorted script paths, from ``git ls-files`` so untracked scratch never appears."""
    names = sorted(p for p in tracked_files(root) if p.startswith('scripts/'))
    groups: dict[str, list[str]] = {}
    for path in names:
        parts = path.split('/')
        if len(parts) != 3 or parts[1] in SKIPPED_GROUPS or parts[2].startswith('_'):
            continue
        if _is_script(root, path):
            groups.setdefault(parts[1], []).append(path)
    return groups


def _first_sentence(text: str) -> str:
    flat = ' '.join(text.split())
    match = re.match(r'(.+?[.!?])(\s|$)', flat)
    return (match.group(1) if match else flat).replace('|', '/')


def describe(path: Path) -> str:
    """First sentence of the script's own header, or ``NO_HEADER``."""
    text = path.read_text(encoding='utf-8')
    if path.suffix == '.py' or (text.startswith('#!') and 'python3' in text.splitlines()[0]):
        try:
            doc = ast.get_docstring(ast.parse(text))
        except SyntaxError:
            doc = None
        return _first_sentence(doc.strip().split('\n\n')[0]) if doc else NO_HEADER
    block: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith('set ') or _NOISE.match(stripped):
            if block:
                break
            continue
        if not stripped.startswith('#'):
            break
        comment = stripped.lstrip('#').strip()
        if not comment:
            # A bare `#` before the first sentence is spacing; one after it ends the paragraph.
            if block:
                break
            continue
        block.append(comment)
    block = [b for b in block if b]
    return _first_sentence(' '.join(block)) if block else NO_HEADER


def render(root: Path) -> str:
    """The generated block, markers included."""
    lines = [BEGIN, '']
    for group, paths in sorted(tracked_scripts(root).items()):
        lines += [f'### `scripts/{group}/`', '', '| Script | What it does |', '|---|---|']
        lines += [f'| `{p}` | {describe(root / p)} |' for p in paths]
        lines.append('')
    lines.append(END)
    return '\n'.join(lines)


def splice(text: str, block: str) -> str:
    """``text`` with the generated block replaced; raises ``ValueError`` without both markers."""
    start, stop = text.find(BEGIN), text.find(END)
    if start == -1 or stop == -1 or stop < start:
        msg = f'{README} needs {BEGIN} and {END} (in that order)'
        raise ValueError(msg)
    return text[:start] + block + text[stop + len(END) :]


def main(argv: list[str] | None = None) -> int:
    """Rewrite the index, or with ``--check`` report whether it is current."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='fail when the index is stale')
    parser.add_argument('--root', type=Path, default=REPO_ROOT)
    args = parser.parse_args(argv)
    readme = args.root / 'scripts' / 'README.md'
    try:
        current = readme.read_text(encoding='utf-8')
        wanted = splice(current, render(args.root))
    except (OSError, ValueError, _baseline.ScanError) as exc:
        sys.stderr.write(f'error: {exc}\n')
        return 2
    if wanted == current:
        return 0
    if args.check:
        sys.stderr.write(
            'scripts/README.md index is out of date; run scripts/build/generate-scripts-index.py\n'
        )
        return 1
    readme.write_text(wanted, encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())
