"""Shared helpers of the operator-script plan tests (``tests/app_plan.py`` does the explaining)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from app_plan import index_scans
from app_plan import render


def plans(db, call: Callable[[], Any], *, forced: bool) -> list[dict[str, Any]]:
    """Each statement ``call`` issues, explained (``forced``: with sequential scans disabled)."""
    captured = capture(db, call)
    assert captured, "the query function issued no statement"
    return [app_explain(db, c, forced=forced) for c in captured]


def unserved(db, call: Callable[[], Any]) -> list[str]:
    """The plans of ``call`` that read no index; a sequential scan fails with its plan."""
    explained = plans(db, call, forced=True)
    for plan in explained:
        assert_no_seq_scan(plan)
    return [render(p) for p in explained if not index_scans(p)]
