r"""The text pass: every reference to a moved file that is visible as text, in one file.

These readers look at the same text and none rewrites what another has read:

1. ``shell_refs`` and ``script_refs``: paths through the file's own folder, in a shell script
   and in a JavaScript or TypeScript file;
2. paths written as a regular expression (``scripts/audit-tests\.py`` in a hook's ``files:``),
   read with the escaped dots taken as dots and written back escaped;
3. paths written with backslashes (``windows-installer\\run.bat``), read with slashes and
   written back as they were; a later part of such a path is never a path of its own;
4. a path right after a ``\t`` or ``\n`` escape (``printf 'x\t./scripts/a.sh'``), whose
   escape letter is not part of it;
5. ``refs.rewrite_token`` on every other path-like token.

Left alone: the import statements of a Python file the syntax-tree pass has read, and a line
marked ``move-map: keep``. A reference the tool can see but cannot settle (two files it could
be) is not rewritten: it is given back as a line for review, which ``--check`` reports.
"""

from __future__ import annotations

import re
from bisect import bisect_right

from move_map import script_refs, shell_refs, spans
from move_map.refs import (
    BARE_RELATIVE,
    SPECIFIER_HOLDERS,
    TOKEN,
    Moves,
    container,
    rewrite_token,
)

Edit = tuple[int, int, str]
_ESCAPED = re.compile(r'(?:[A-Za-z0-9_$@~+/-]|\\[.-])+')
_PLAIN = re.compile(r'[A-Za-z0-9_/.$@~-]+')
#: A tab or newline escape and the token after it; an escaped backslash (``\\t``) is not one.
_AFTER_ESCAPE = re.compile(r'(?<!\\)\\[nt]([A-Za-z0-9_.$@~+/-]+)')


def _escaped(text: str, holder: str, moves: Moves) -> list[Edit]:
    r"""Rewrites of the paths written with every dot escaped, as a regular expression has them.

    A pattern that escapes its hyphens as well (``scripts/docker\-build\-push\.sh``, as the
    shfmt hook's ``exclude:`` does) is read the same way and written back so.
    """
    edits = []
    for match in _ESCAPED.finditer(text) if '\\.' in text else ():
        written = match.group(0).rstrip('$')  # a closing ``$`` is the pattern's end anchor
        if '\\.' not in written:
            continue
        plain = written.replace('\\.', '.').replace('\\-', '-')
        new = rewrite_token(plain, holder, moves, from_folder=False)
        if new != plain and _PLAIN.fullmatch(new):
            end = match.start() + len(written)
            new = new.replace('.', '\\.')
            new = new.replace('-', '\\-') if '\\-' in written else new
            edits.append((match.start(), end, new))
    return edits


def _backslashed(text: str, holder: str, moves: Moves) -> tuple[list[Edit], list[spans.Span]]:
    """Paths written with backslashes: the rewrite of each whole path, and what was read.

    The path is looked up with its separators as slashes and written back with the separator
    it had. What follows its first backslash is marked read, so a later part is never taken
    for a path from the repository root.
    """
    edits, read = [], []
    for start, first, end in spans.backslash_paths(text):
        written = text[start:end]
        separator = '\\\\' if '\\\\' in written else '\\'
        plain = written.replace(separator, '/')
        new = rewrite_token(plain, holder, moves, from_folder=False)
        if new != plain and '\\' not in plain:
            edits.append((start, end, new.replace('/', separator)))
            read.append((start, end))
        else:
            read.append((first, end))
    return edits, read


def _after_escape(text: str, holder: str, moves: Moves) -> list[Edit]:
    r"""Rewrites of the paths that follow a ``\t`` or ``\n`` escape in a string.

    The token reader takes the escape's letter for the start of the path (``t./scripts/a.sh``)
    and the backslash reader takes the escape for a separator, so neither finds the path.
    """
    edits = []
    for match in _AFTER_ESCAPE.finditer(text) if '\\' in text else ():
        token = match.group(1)
        new = rewrite_token(token, holder, moves, from_folder=False)
        if new != token:
            edits.append((match.start(1), match.end(1), new))
    return edits


def _tokens(
    text: str, holder: str, moves: Moves
) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """Per token: its rewrite, its rewrite in a special place, and why it needs review.

    The special place is a link target of a Markdown page (the only text of a page read from
    the page's folder) or a module specifier of a script (written with an alias, not ``../``).
    """
    tokens = {token for token in TOKEN.findall(text) if '/' in token or '.' in token}
    page = holder.endswith(BARE_RELATIVE)
    script = holder.endswith(SPECIFIER_HOLDERS)
    changed: dict[str, str] = {}
    special: dict[str, str] = {}
    doubts: dict[str, str] = {}
    for token in tokens:
        mounted, doubt = container(token, moves)
        if doubt is not None:
            doubts[token] = doubt
            continue
        new = mounted or rewrite_token(token, holder, moves, from_folder=not page)
        if new != token:
            changed[token] = new
        if page or (script and token.startswith('.')):
            there = rewrite_token(token, holder, moves, specifier=script)
            if there != new:
                special[token] = there
    return changed, special, doubts


def rewrite_text(
    text: str,
    holder: str,
    moves: Moves,
    skip_imports: bool = False,
    review: list[str] | None = None,
) -> str:
    """A file's text after the moves. ``holder`` is the file's path before this run.

    ``skip_imports``: the syntax-tree pass has rewritten this Python file's import statements.
    ``review`` collects ``LINE: what the tool saw`` for each reference it would not settle.
    In a Markdown page only a link target is read from the page's folder; a path anywhere
    else on the page is read from the repository root.
    """
    if not moves.paths:
        return text
    edits: list[Edit] = []
    read: list[spans.Span] = []
    doubtful: list[tuple[int, str]] = []
    if shell_refs.is_shell(holder, text) and '$' in text:
        edits, read, doubtful = shell_refs.collect(text, holder, moves)
    if script_refs.applies(holder, text):
        edits, read = script_refs.collect(text, holder, moves)
    escaped = _escaped(text, holder, moves)
    edits += [edit for edit in escaped if not spans.inside(read, edit[0])]
    windows, parts = _backslashed(text, holder, moves)
    edits += [edit for edit in windows if not spans.inside(read, edit[0])]
    escapes = [
        edit for edit in _after_escape(text, holder, moves) if not spans.inside(read, edit[0])
    ]
    edits += escapes
    changed, special, doubts = _tokens(text, holder, moves)
    if not (edits or changed or special or doubts or doubtful):
        return text
    read = spans.merged(read + parts + [(start, end) for start, end, _new in escaped + escapes])
    places: list[spans.Span] = []
    if special:
        page = holder.endswith(BARE_RELATIVE)
        places = spans.markdown_links(text) if page else spans.module_specifiers(text)
    for match in TOKEN.finditer(text) if changed or special or doubts else ():
        token = match.group(0)
        if spans.inside(read, match.start()):
            continue
        if token in doubts:
            doubtful.append((match.start(), doubts[token]))
        new = changed.get(token)
        if token in special and spans.inside(places, match.start()):
            new = special[token]
        if new is not None and new != token:
            edits.append((match.start(), match.end(), new))
    skip = spans.merged(
        (spans.python_imports(text) if skip_imports else []) + spans.kept_lines(text)
    )
    if review is not None and doubtful:
        starts = spans.line_starts(text)
        review += [
            f'{bisect_right(starts, at)}: {why}'
            for at, why in sorted(doubtful)
            if not spans.inside(skip, at)
        ]
    pieces, last = [], 0
    for start, end, new in sorted(edits):
        if start < last or spans.inside(skip, start):
            continue
        pieces += [text[last:start], new]
        last = end
    return ''.join([*pieces, text[last:]])
