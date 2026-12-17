"""Undo the one rendering change a pg_dump round trip makes to catalog expression text.

A CHECK constraint or partial-index predicate is stored as a parse tree (``pg_constraint.conbin``,
``pg_index.indpred``) and ``pg_get_constraintdef`` / ``pg_get_indexdef`` decompile that tree, so
the text depends on how the expression was parsed. ``col IN ('a', 'b')`` on a ``varchar``
column decompiles as ``(col)::text = ANY ((ARRAY['a'::character varying, ...])::text[])``;
``pg_dump`` writes exactly that, and restoring it parses a cast of an ``ARRAY[]`` constructor,
which ``transformTypeCast`` (``src/backend/parser/parse_expr.c``) pushes into the elements. The
restored tree decompiles as ``ANY (ARRAY[('a'::character varying)::text, ...])``: same values,
same order, same column, a different tree. Every database restored from a dump (the released
schema fixtures, and any install restored from ``./opentr.sh backup``) carries the second form,
and the next dump and restore keeps it, so no migration can make the text converge.

``canonical_array_casts`` rewrites the restored form back to the created form and nothing else:
a uniform list of quoted literals, each cast ``::src`` then ``::dst``. Values and their order are
kept verbatim, so two lists that differ in any value still differ after it.
"""

from __future__ import annotations

import re

_LITERAL = r"'(?:[^']|'')*'"
_TYPE = r"[a-z][a-z0-9_ ]*"
_ELEMENT = rf"\(({_LITERAL})::({_TYPE})\)::({_TYPE})"
_ELEMENT_RE = re.compile(_ELEMENT)
_ARRAY_RE = re.compile(rf"ARRAY\[((?:{_ELEMENT})(?:, {_ELEMENT})*)\]")


def _created_form(match: re.Match[str]) -> str:
    """``ARRAY[('a'::s)::d, ...]`` as ``(ARRAY['a'::s, ...])::d[]``, or unchanged if mixed."""
    elements = [m.groups() for m in _ELEMENT_RE.finditer(match.group(1))]
    casts = {(src, dst) for _, src, dst in elements}
    if len(casts) != 1:
        return match.group(0)
    ((src, dst),) = casts
    return f"(ARRAY[{', '.join(f'{lit}::{src}' for lit, _, _ in elements)}])::{dst}[]"


def canonical_array_casts(definition: str) -> str:
    """``definition`` with every dump-restored ``ARRAY[]`` cast list in its created form."""
    return _ARRAY_RE.sub(_created_form, definition)
