"""Shell paths written from the script's own folder: ``"$SCRIPT_DIR/lib/x.sh"``.

A token search reads ``$VAR/x`` as ``x`` from the repository root, which is wrong whenever the
variable is another folder. This pass reads the folder from the file itself, for the ways of
setting it that say exactly which folder is meant:

- ``DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"`` and the same with ``"$0"``: the
  script's folder (Bash manual, "Bash Variables", ``BASH_SOURCE``:
  https://www.gnu.org/software/bash/manual/bash.html#index-BASH_005fSOURCE);
- ``ROOT="$(cd "$DIR/.." && pwd)"``, ``LIB="$DIR/lib"``, ``UP="$(dirname "$DIR")"``: a folder
  reached from one already known;
- ``"$(dirname "$0")/x"`` written in place.

A path through such a folder is rewritten when its file moved, and re-anchored when the script
itself moves (so the script keeps pointing at the same files). A variable the file does not
set, or sets twice, or sets any other way, is unknown: its paths are left to the token search,
and one that could name a moved file only from some other folder is given back for review.
"""

from __future__ import annotations

import posixpath
import re

from move_map.refs import Moves
from move_map.spans import Span

Edit = tuple[int, int, str]
Folder = tuple[str, str]  # where the folder is before this run, and after it

_NAME = r'[A-Za-z_]\w*'
_PATH = r'(?:/[A-Za-z0-9_.+-]+)'
_OWN = r'\$\(\s*dirname\s+(?:--\s+)?"?\$\{?(?:0|BASH_SOURCE(?:\[0\])?)\}?"?\s*\)'
_FROM = rf'"?(?:(?P<own>{_OWN})|\$\{{?(?P<name>{_NAME})\}}?)"?(?P<path>{_PATH}*)"?'
ANCHOR = re.compile(
    rf'(?P<anchor>\$\{{(?P<braced>{_NAME})\}}|\$(?P<plain>{_NAME})|{_OWN})(?P<path>{_PATH}+)'
)
_ASSIGN = re.compile(
    rf'^[ \t]*(?:(?:readonly|local|export|typeset|declare(?:[ \t]+-\w+)*)[ \t]+)?({_NAME})=(.*)$',
    re.M,
)
_SHEBANG = re.compile(r'\b(?:ba|da|k|z)?sh\b')
_SHAPES = (
    (re.compile(rf'"?\$\(\s*cd\s+(?:--\s+)?{_FROM}\s*&&\s*pwd(?:\s+-P)?\s*\)"?'), 0),
    (re.compile(_FROM), 0),
    (re.compile(rf'"?\$\(\s*dirname\s+(?:--\s+)?{_FROM}\s*\)"?'), 1),
)


def is_shell(holder: str, text: str) -> bool:
    """A shell script: by its suffix, or by a ``#!`` line that names a shell."""
    first = text[: text.find('\n')] if text.startswith('#!') else ''
    return holder.endswith(('.sh', '.bash')) or _SHEBANG.search(first) is not None


def _join(folder: str, path: str) -> str | None:
    """``folder`` + ``path`` as a repository path (``''`` is the root); None above the root."""
    joined = posixpath.normpath(posixpath.join(folder, path.lstrip('/')))
    if joined.startswith('..'):
        return None
    return '' if joined == '.' else joined


def _reach(base: Folder, path: str, up: int, moves: Moves) -> Folder | None:
    """The folder ``path`` (then ``up`` levels up) from ``base``, before and after this run.

    A folder that exists and is reached by a path is the same folder afterwards (or where it
    moved as a whole): that path is re-anchored. Any other is whatever the unchanged text
    reaches from the new place.
    """
    old, new = _join(base[0], path), _join(base[1], path)
    if old is None or new is None:
        return None
    if path and (old == '' or old in moves.folders):
        new = moves.target(old)
    for _ in range(up):
        old, new = posixpath.dirname(old), posixpath.dirname(new)
    return old, new


def folders(text: str, own: Folder, moves: Moves) -> dict[str, Folder | None]:
    """Each variable the script sets, as the folder it holds; None when the tool cannot tell."""
    table: dict[str, Folder | None] = {}
    for name, value in _ASSIGN.findall(text):
        found: Folder | None = None
        for shape, up in _SHAPES:
            match = shape.fullmatch(value.strip())
            if match is None:
                continue
            base = own if match['own'] else table.get(match['name'])
            found = None if base is None else _reach(base, match['path'], up, moves)
            break
        table[name] = found if name not in table or table[name] == found else None
    return table


def _doubt(match: re.Match[str], name: str, was_set: bool, moves: Moves) -> str | None:
    """Why a path through an unknown folder may be stale, or None when nothing says so."""
    path = match['path']
    if '..' not in path and path[1:] in moves.paths:
        return None  # read from the root by the token search, as it always was
    tail = path.rpartition('/../')[2].lstrip('/')
    for old in moves.by_leaf.get(posixpath.basename(tail), ()):
        new = moves.paths[old]
        if f'/{old}'.endswith(f'/{tail}') and not f'/{new}'.endswith(f'/{tail}'):
            why = 'is set in a way the tool does not read' if was_set else 'is not set in this file'
            return f'{match.group(0)} may name {old}, now {new} (${name} {why})'
    return None


def collect(
    text: str, holder: str, moves: Moves
) -> tuple[list[Edit], list[Span], list[tuple[int, str]]]:
    """(rewrites, the stretches this pass has read, lines for review) for one shell script."""
    own = (posixpath.dirname(holder), posixpath.dirname(moves.moving.get(holder, holder)))
    table = folders(text, own, moves)
    edits: list[Edit] = []
    read: list[Span] = []
    review: list[tuple[int, str]] = []
    for match in ANCHOR.finditer(text):
        name = match['braced'] or match['plain']
        base = own if name is None else table.get(name)
        if base is None:
            doubt = _doubt(match, name or '', name in table, moves)
            if doubt is not None:
                review.append((match.start(), doubt))
            continue
        read.append(match.span())
        old = _join(base[0], match['path'])
        if old is None or not (old == '' or old in moves.known or old in moves.folders):
            continue
        new = posixpath.relpath(moves.target(old) or '.', base[1] or '.')
        written = f'{match["anchor"]}/{new}'
        if written != match.group(0):
            edits.append((match.start(), match.end(), written))
    return edits, read, review
