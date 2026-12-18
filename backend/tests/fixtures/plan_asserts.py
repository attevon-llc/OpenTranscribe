"""The two assertions the repository plan tests share, on statements ``app_plan.capture`` took."""

from __future__ import annotations

from typing import Any

from app_plan import app_explain
from app_plan import assert_no_seq_scan


def assert_indexed(db, captured: list[Any], statements: int = 1) -> None:
    """``captured`` holds ``statements`` statements and none reads a table sequentially.

    Each is EXPLAINed with ``enable_seqscan = off``: a plan that still scans has no usable index.
    """
    assert len(captured) == statements
    for statement in captured:
        assert_no_seq_scan(app_explain(db, statement, forced=True))


def assert_statements(captured: list[Any], statements: int = 1) -> None:
    """For a maintenance scan with no key to index: only the statement count is pinned."""
    assert len(captured) == statements
