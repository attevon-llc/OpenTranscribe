"""Plan assertions shared by the tag query plan tests (the capture itself is ``app_plan``'s)."""

from __future__ import annotations

from collections.abc import Iterable

from app_plan import Captured
from app_plan import app_explain
from app_plan import assert_no_seq_scan


def assert_indexed(
    db, captured: list[Captured], tables: str | Iterable[str] | None = None
) -> list[str]:
    """Every captured statement is served without a sequential scan (of ``tables``, if given).

    The plan is read with sequential scans disabled, so a scan that still shows has no usable
    index at all. Returns the statement texts, for a count assertion.
    """
    assert captured, "the call issued no statement"
    for statement in captured:
        assert_no_seq_scan(app_explain(db, statement, forced=True), tables)
    return [c.statement for c in captured]


def assert_plans_cleanly(db, captured: list[Captured]) -> list[str]:
    """Every captured statement plans as the request role, without JIT or a spill.

    For the vocabulary reads, whose visibility predicate is an OR over arms no single index
    serves, so the ``tag`` table is read whole by design and a forced plan would only show
    that. The probes inside the arms are covered by the forced tests of their own functions.
    """
    assert captured, "the call issued no statement"
    for statement in captured:
        app_explain(db, statement)
    return [c.statement for c in captured]
