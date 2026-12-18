"""Stretches of a file's text that the text pass must not rewrite, as ``(start, end)`` offsets.

- The import statements of a Python file: the syntax-tree pass (``python_refs``) owns them. A
  text search cannot tell ``from app.api.endpoints.live import live`` written by that pass (the
  package ``live``, the module ``live``) from an old import of the module ``live``.

Python's own ``ast`` gives each statement its lines ("ast: Node classes", ``lineno`` and
``end_lineno``, https://docs.python.org/3.12/library/ast.html#ast.AST.end_lineno); parsing with
it costs far less than a second LibCST parse.
"""

from __future__ import annotations

import ast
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


def inside(spans: list[Span], offset: int) -> bool:
    """True when ``offset`` is in one of ``spans`` (sorted, not overlapping)."""
    at = bisect_right(spans, offset, key=lambda span: span[0]) - 1
    return at >= 0 and spans[at][0] <= offset < spans[at][1]
