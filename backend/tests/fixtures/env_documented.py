"""Where a deployment variable counts as documented: the short template or the generated reference.

``.env.example`` holds only the basic set (plan 04 ENV-3); every other name, with its default,
tier and reader, is a row of the generated block of
``docs-site/docs/configuration/environment-variables.md`` (``scripts/build/generate-env-reference.py``,
kept current by ``tooling/test_env_reference.py``). A test that asks "is this name documented for
an operator?" asks both; a test that asks "what does a fresh install get?" asks the template only.
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

from tests.fixtures.stack_preflight import find_repo_root

#: Searched, not ``parents[3]``: the mutation harness runs the suite from a copy under
#: ``backend/mutants/``, one level deeper, where a fixed index lands on ``backend/``.
REPO_ROOT = find_repo_root(Path(__file__))
ENV_EXAMPLE = REPO_ROOT / ".env.example"
REFERENCE_PAGE = REPO_ROOT / "docs-site/docs/configuration/environment-variables.md"
_BEGIN = "{/*BEGIN GENERATED"
_END = "{/*END GENERATED*/}"
_ROW = re.compile(r"^\| `([A-Z][A-Z0-9_]*)` \|(.*)$", re.M)
_TEMPLATE_LINE = re.compile(r"^#?\s*([A-Z_][A-Z0-9_]*)=")


def template_names(text: str | None = None) -> set[str]:
    """Names ``.env.example`` sets or shows commented (``#NAME=``, ``# NAME=``)."""
    source = ENV_EXAMPLE.read_text(encoding="utf-8") if text is None else text
    return {m.group(1) for m in map(_TEMPLATE_LINE.match, source.splitlines()) if m}


def _block(text: str) -> str:
    assert _BEGIN in text and _END in text, "the reference page has no generated block"
    return text.split(_BEGIN, 1)[1].split(_END, 1)[0]


@cache
def reference_rows() -> dict[str, str]:
    """Each reference row's name and the rest of its row (default, readers, page)."""
    block = _block(REFERENCE_PAGE.read_text(encoding="utf-8"))
    return {m.group(1): m.group(2) for m in _ROW.finditer(block)}


def reference_names(text: str | None = None) -> set[str]:
    """Names with a row in the generated reference block."""
    if text is None:
        return set(reference_rows())
    return {m.group(1) for m in _ROW.finditer(_block(text))}


def documented_names() -> set[str]:
    """Names an operator can find: the template's plus the reference page's."""
    return template_names() | reference_names()


def reference_default(name: str) -> str | None:
    """The reference row's default for ``name`` (``None`` when the row has none)."""
    rest = reference_rows()[name]
    first = rest.split("|", 1)[0].strip()
    return first.strip("`") if first else None
