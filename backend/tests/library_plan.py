"""Helpers the library-world plan tests share (import as ``library_plan``, like ``app_plan``).

Each helper explains a call as the request role through ``app_plan`` and refuses a sequential
scan of a table that is big on ``plan_worlds.LIBRARY_SEED``; the ``sql_*`` ones read ids and
scalars straight from the seeded world.
"""

from __future__ import annotations

from typing import Any

from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from app_plan import explain_last
from app_plan import render
from app_plan import rows_read
from plan_worlds import index_names_read
from sqlalchemy import text

BIG_TABLES = ("media_file", "transcript_segment", "speaker", "chat_message", "user")
#: Tables that hold a few hundred rows on the library world, as in a real library: reading one
#: whole is the planner's right answer, so a bound on a point or pick read is taken beyond them.
SMALL_TABLES = frozenset({"collection", "collection_share"})

#: A heavy owner's completed, available organization files, in upload order.
READY_FILES = (
    "SELECT uuid FROM media_file WHERE user_id = :o AND organization_id = :org "
    "AND status = 'completed' AND deleted_at IS NULL AND NOT is_quarantined ORDER BY id"
)


def plan_of(db, call) -> dict[str, Any]:
    """The plan of the last statement ``call`` issued; no big table is scanned sequentially."""
    plan: dict[str, Any] = explain_last(db, call, analyze=True)
    assert_no_seq_scan(plan, BIG_TABLES)
    return plan


def plans_of(db, call) -> list[dict[str, Any]]:
    """Every statement ``call`` issued, explained; none scans a big table sequentially."""
    plans: list[dict[str, Any]] = [app_explain(db, c, analyze=True) for c in capture(db, call)]
    assert plans, "the call issued no statement"
    for plan in plans:
        assert_no_seq_scan(plan, BIG_TABLES)
    return plans


def scanned_beyond(node: dict[str, Any], small: frozenset[str] = SMALL_TABLES) -> int:
    """``app_plan.scanned`` (the most rows any node read or filtered away), not counting the
    scans of ``small`` tables."""
    own = 0
    if node.get("Relation Name") not in small:
        own = int(node.get("Actual Rows", 0)) + int(node.get("Rows Removed by Filter", 0))
    return max([own, *(scanned_beyond(child, small) for child in node.get("Plans", []))])


_SHARE_FANOUT = text(
    "SELECT count(*) FROM collection_member m WHERE m.collection_id IN ("
    "SELECT s.collection_id FROM collection_share s WHERE s.target_user_id = :u "
    "OR s.target_group_id IN (SELECT g.group_id FROM user_group_member g WHERE g.user_id = :u))"
)


def assert_pick_scoped(db, plan: dict[str, Any], user_id: int, picks: int) -> None:
    """A readable-set check scoped to ``picks`` files reads the picks, not the readable set.

    ``media_file`` is read at most ten times per pick. Every other node stays under ten rows per
    pick plus the caller's share fan-out (the members of the collections shared with them or a
    group of theirs): with few shares the planner may lead a share arm from them and keep the
    picks, rather than probe each pick, and either way it never walks the owned set or the
    organization route, which is what reading the whole readable set did (tens of thousands).
    """
    fanout = int(db.execute(_SHARE_FANOUT, {"u": user_id}).scalar_one())
    assert rows_read(plan, "media_file") <= 10 * picks, render(plan)
    assert scanned_beyond(plan) <= 10 * picks + fanout, render(plan)


def reads_one_of(plan: dict[str, Any], names: set[str]) -> None:
    assert index_names_read(plan) & names, f"none of {sorted(names)} read\n{render(plan)}"


def sql_ids(db, sql: str, **params) -> list[int]:
    return [int(r[0]) for r in db.execute(text(sql), params)]


def sql_one(db, sql: str, **params) -> Any:
    return db.execute(text(sql), params).scalar_one()


def sql_strs(db, sql: str, **params) -> list[str]:
    return [str(r[0]) for r in db.execute(text(sql), params)]
