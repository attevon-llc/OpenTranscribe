"""JavaScript and TypeScript paths joined to the file's own folder.

``resolve(__dirname, 'ui/ProgressBar.svelte')``, ``join(__dirname, '..', 'styles', 'theme.css')``
and the same on ``import.meta.dirname`` (Node, "import.meta.dirname":
https://nodejs.org/api/esm.html#importmetadirname) or on a name that holds one of them
(``const dir = __dirname``, ``const SRC = resolve(__dirname, '..', '..')``). Convention tests
under ``frontend/src`` read source files this way. When every part after the folder is a
string, the path says exactly which file or folder it means: it is rewritten when that file
moved and re-anchored when the test itself moves. A path that is not in the tree (a build
output) and a call with a part that is not a string are left as written.
"""

from __future__ import annotations

import posixpath
import re

from move_map.refs import Moves
from move_map.spans import Span

Edit = tuple[int, int, str]
Folder = tuple[str, str]  # where the folder is before this run, and after it

SUFFIXES = ('.ts', '.js', '.mjs', '.cjs', '.svelte')
_OWN = r'__dirname|import\.meta\.dirname'
_NAME = r'[A-Za-z_$][\w$]*'
_STRING = r"""(?:'[^'\n]*'|"[^"\n]*")"""
_CALL = re.compile(
    rf'\b(?:path\.)?(?:resolve|join)\(\s*(?P<base>{_OWN}|{_NAME})'
    rf'(?P<parts>(?:\s*,\s*{_STRING})*)\s*,?\s*\)'
)
_ALIAS = re.compile(rf'\b(?:const|let|var)\s+({_NAME})\s*=\s*(?:{_OWN})\s*;?\s*$', re.M)
_BINDS = re.compile(rf'\b(?:const|let|var)\s+({_NAME})\s*=\s*$')
_OWN_NAME = re.compile(_OWN)


def applies(holder: str, text: str) -> bool:
    """A script that names its own folder."""
    return holder.endswith(SUFFIXES) and _OWN_NAME.search(text) is not None


def _bound_name(text: str, call: re.Match[str]) -> str | None:
    """``NAME`` when the call is all of ``const NAME = <call>;``."""
    line = text.rfind('\n', 0, call.start()) + 1
    end = text.find('\n', call.end())
    after = text[call.end() : len(text) if end < 0 else end]
    binds = _BINDS.search(text[line : call.start()])
    return binds.group(1) if binds and not after.strip(' \t;') else None


def collect(text: str, holder: str, moves: Moves) -> tuple[list[Edit], list[Span]]:
    """(rewrites, the stretches this pass has read) for one script."""
    own = (posixpath.dirname(holder), posixpath.dirname(moves.moving.get(holder, holder)))
    table: dict[str, Folder] = dict.fromkeys(_ALIAS.findall(text), own)
    edits: list[Edit] = []
    read: list[Span] = []
    for call in _CALL.finditer(text):
        base = own if _OWN_NAME.fullmatch(call['base']) else table.get(call['base'])
        if base is None:
            continue
        read.append(call.span())
        literals = re.findall(_STRING, call['parts'])
        parts = [literal[1:-1] for literal in literals]
        old = posixpath.normpath(posixpath.join(base[0], *parts))
        old = '' if old == '.' else old
        if old.startswith('..') or not (old == '' or old in moves.known or old in moves.folders):
            continue
        new = moves.target(old)
        name = _bound_name(text, call)
        if name is not None and old not in moves.known:
            table[name] = (old, new)
        reached = posixpath.relpath(new or '.', base[1] or '.')
        whole = len(parts) == 1 and '/' in parts[0]  # written as one string: stays one
        after = [] if reached == '.' else [reached] if whole else reached.split('/')
        if after != parts and posixpath.normpath('/'.join(parts or ['.'])) != reached:
            quote = literals[0][0] if literals else "'"
            written = ''.join(f', {quote}{part}{quote}' for part in after)
            edits.append((*call.span('parts'), written))
    return edits, read
