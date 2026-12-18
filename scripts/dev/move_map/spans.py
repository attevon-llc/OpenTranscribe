"""Stretches of a file's text that the text pass must not rewrite, as ``(start, end)`` offsets.

- The import statements of a Python file: the syntax-tree pass (``python_refs``) owns them. A
  text search cannot tell ``from app.api.endpoints.live import live`` written by that pass (the
  package ``live``, the module ``live``) from an old import of the module ``live``.
- A line that says ``move-map: keep``: an old path written on purpose.
- In a Markdown page, everything that is not a link target is read as typed in the repository
  root (a command in a code block does not move with the page); ``markdown_links`` gives the
  stretches that ARE link targets (CommonMark 0.31 "Links" and "Link reference definitions",
  https://spec.commonmark.org/0.31.2/#links; MDX ``import`` lines).
- A path written with backslashes (a Windows batch file, an installer script): it is one path,
  rewritten whole or not at all (``backslash_paths``).

Python's own ``ast`` gives each statement its lines ("ast: Node classes", ``lineno`` and
``end_lineno``, https://docs.python.org/3.12/library/ast.html#ast.AST.end_lineno); parsing with
it costs far less than a second LibCST parse.
"""

from __future__ import annotations

import ast
import re
from bisect import bisect_right

Span = tuple[int, int]


def line_starts(text: str) -> list[int]:
    """The offset at which each line of ``text`` starts."""
    starts = [0]
    for line in text.splitlines(keepends=True):
        starts.append(starts[-1] + len(line))
    return starts


def python_imports(source: str) -> list[Span]:
    """The span of every ``import`` and ``from ... import`` statement; none when it does not parse."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    starts = line_starts(source)
    return sorted(
        (starts[node.lineno - 1], starts[min(node.end_lineno or node.lineno, len(starts) - 1)])
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
    )


def merged(spans: list[Span]) -> list[Span]:
    """``spans`` sorted, with the ones that touch or overlap made one."""
    out: list[Span] = []
    for start, end in sorted(spans):
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(end, out[-1][1]))
        else:
            out.append((start, end))
    return out


def inside(spans: list[Span], offset: int) -> bool:
    """True when ``offset`` is in one of ``spans`` (sorted, not overlapping)."""
    at = bisect_right(spans, offset, key=lambda span: span[0]) - 1
    return at >= 0 and spans[at][0] <= offset < spans[at][1]


#: Written on a line (in a comment of the file's kind) to keep the old path that line names.
KEEP = re.compile(r'move-map:\s*keep')
_CODE = re.compile(r'^(`{3,}|~{3,})[^\n]*\n.*?^\1[^\n]*$|`[^`\n]+`', re.M | re.S)
_LINK = re.compile(
    r'\]\(\s*<?([^)\s>]+)'  # [text](target)
    r'|^ {0,3}\[[^\]\n]+\]:[ \t]*<?([^\s>]+)'  # [label]: target
    r'|\b(?:href|src)=["\']([^"\'\n]+)'  # <a href="target">, <img src="target">
    r'|^import\b[^\n\'"]*["\']([^"\'\n]+)'  # MDX: import X from 'target'
    r'|\brequire\(\s*["\']([^"\'\n]+)',  # MDX: require('target')
    re.M,
)
#: ``config\docker-compose.yml``: segments joined by one backslash, or by the two a string
#: literal writes. A backslash before a dot is a regular expression's escape, not a separator.
#: A match starts only where a run of path characters starts: a run with no backslash after it
#: fails from every later start too, and retrying each one made a long run quadratic (732 s of
#: ``--check`` on the merged tree went to this pattern; 3.8 s with the lookbehind, same spans).
_BACKSLASH_PATH = re.compile(
    r'(?<![A-Za-z0-9_.$@~+/-])[A-Za-z0-9_.$@~+/-]+(?:\\{1,2}[A-Za-z0-9_][A-Za-z0-9_.$@~+/-]*)+'
)


def backslash_paths(text: str) -> list[tuple[int, int, int]]:
    r"""``(start, first backslash, end)`` of every path written with backslashes.

    What follows the first backslash is a later part of that path (``config\compose.yml`` is
    not the ``compose.yml`` of the repository root), so it is never a reference of its own.
    """
    if '\\' not in text:
        return []
    return [
        (match.start(), text.index('\\', match.start()), match.end())
        for match in _BACKSLASH_PATH.finditer(text)
    ]


def kept_lines(text: str) -> list[Span]:
    """The span of every line marked ``move-map: keep``."""
    found = []
    for mark in KEEP.finditer(text):
        end = text.find('\n', mark.end())
        found.append((text.rfind('\n', 0, mark.start()) + 1, len(text) if end < 0 else end))
    return found


def markdown_links(text: str) -> list[Span]:
    """The span of every link target of a Markdown page that is outside code."""
    code = [match.span() for match in _CODE.finditer(text)]
    return [
        match.span(match.lastindex or 0)
        for match in _LINK.finditer(text)
        if not inside(code, match.start())
    ]


_SPECIFIER = re.compile(
    r'(?:\bfrom\s+|\bimport\s*\(\s*|\bimport\s+|\brequire\(\s*'
    r'|\bvi\.(?:mock|doMock|unmock|importActual|importMock)\s*(?:<[^>]*>)?\(\s*)'
    r'["\']([^"\'\n]+)'
)


def module_specifiers(text: str) -> list[Span]:
    """The span of every module specifier of a script: what ``import``, ``from`` and ``vi.mock`` name."""
    return [match.span(1) for match in _SPECIFIER.finditer(text)]
