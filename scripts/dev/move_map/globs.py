"""``import.meta.glob`` patterns that match fewer files after a move.

A glob has no single target to rewrite: ``import.meta.glob('./icons/*.svelte')`` keeps working
or silently finds nothing. The tool therefore counts each pattern's matches before and after
and reports a pattern that lost files, for the work item to fix by hand. Pattern rules: Vite,
"Glob Import" (https://vite.dev/guide/features.html#glob-import): relative to the importing
file, or from the project root (``frontend/``) when it starts with ``/``.
"""

from __future__ import annotations

import posixpath
import re

from move_map.refs import FRONTEND, Moves

_CALL = re.compile(r'import\.meta\.glob\(\s*(\[[^\]]*\]|[\'"][^\'"]+[\'"])')
_STRING = re.compile(r'[\'"]([^\'"]+)[\'"]')


def _regex(pattern: str) -> re.Pattern[str]:
    out = ''
    for piece in re.split(r'(\*\*/|\*\*|\*|\?|\{[^}]*\})', pattern):
        if piece == '**/':
            out += '(?:.*/)?'
        elif piece == '**':
            out += '.*'
        elif piece == '*':
            out += '[^/]*'
        elif piece == '?':
            out += '[^/]'
        elif piece.startswith('{'):
            out += '(?:' + '|'.join(re.escape(choice) for choice in piece[1:-1].split(',')) + ')'
        else:
            out += re.escape(piece)
    return re.compile(out)


def _count(pattern: str, holder: str, files: frozenset[str]) -> int:
    if pattern.startswith('!'):
        return 0
    if pattern.startswith('/'):
        anchored = FRONTEND + pattern[1:]
    else:
        anchored = posixpath.normpath(posixpath.join(posixpath.dirname(holder), pattern))
    matcher = _regex(anchored)
    return sum(1 for path in files if matcher.fullmatch(path))


def losses(text: str, holder: str, moves: Moves) -> list[str]:
    """One line per glob pattern of ``holder`` (old path) that matches fewer files after the moves."""
    if 'import.meta.glob' not in text:
        return []
    after_files = frozenset(moves.target(path) for path in moves.known)
    new_holder = moves.target(holder)
    found = []
    for call in _CALL.finditer(text):
        for pattern in _STRING.findall(call.group(1)):
            before = _count(pattern, holder, moves.known)
            after = _count(pattern, new_holder, after_files)
            if after < before:
                found.append(
                    f'{new_holder}: import.meta.glob({pattern!r}) matched {before} files, now {after}'
                )
    return found
