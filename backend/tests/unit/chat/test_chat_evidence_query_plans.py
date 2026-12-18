"""The chat evidence statements plan over a library-sized world and batch per turn.

Every statement of ``chat_evidence_queries``, ``aggregation_queries.speaker_facts_rows`` and
``speaker_roster_queries`` is captured and explained in natural mode as the request role
(``app_plan``) over ``plan_worlds.LIBRARY_SEED``. Needs Postgres. Asserted: no sequential scan
of a big table, a batch read is ONE statement, and a speaker roster for several candidates is
ONE ``UNION ALL`` statement (it used to be one query per candidate).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from plan_worlds import LIBRARY_SEED
from sqlalchemy import text

from app.core.tenancy import UNSCOPED
from app.models.media import MediaFile
from app.services.access.permission_service import PermissionService
from app.services.chat import chat_evidence_queries as ceq
from app.services.chat import citation_scrub_queries as csq
from app.services.chat import speaker_roster_queries as srq
from app.services.chat.aggregation_queries import speaker_facts_rows
from app.services.chat.speaker_roster import build_candidate_roster
from app.services.privacy.redact_view import PrivacyView

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED
#: ``file_facts`` is empty in the library seed, so the planner reads it sequentially by design.
BIG_TABLES = ("media_file", "transcript_segment", "speaker", "chat_conversation", "chat_message")
#: Name -> why a sequential scan of a big table is accepted for it.
FULL_SCANS = {
    "rewrite_citations_naming": (
        "only run once the GIN probe hit; its EXISTS over jsonb_array_elements is not indexable"
    ),
    "rewrite_orphaned_citations": "the daily recovery pass is a set-based scan of chat_message",
    "speaker_facts_rows": "the caller's predicate is the accessible-files subquery, a scan by design",
}

CASES: dict[str, Callable[[Any, list[int], list[str], int], object]] = {
    "scope_map_rows": lambda db, ids, uuids, cid: ceq.scope_map_rows(db, uuids, use_summaries=True),
    "scope_map_rows_digest_only": lambda db, ids, uuids, cid: ceq.scope_map_rows(
        db, uuids, use_summaries=False
    ),
    "facts_and_keyphrases": lambda db, ids, uuids, cid: ceq.facts_and_keyphrases(db, ids),
    "digests_by_file": lambda db, ids, uuids, cid: ceq.digests_by_file(db, ids),
    "scan_row": lambda db, ids, uuids, cid: ceq.scan_row(db, ids[0]),
    "scan_rows_by_file": lambda db, ids, uuids, cid: ceq.scan_rows_by_file(db, ids),
    "segments_in_window": lambda db, ids, uuids, cid: ceq.segments_in_window(db, ids[0], 0.0, 30.0),
    "segments_by_ids": lambda db, ids, uuids, cid: ceq.segments_by_ids(db, [1, 2, 3]),
    "languages_of_files": lambda db, ids, uuids, cid: ceq.languages_of_files(db, uuids),
    "citations_name_any": lambda db, ids, uuids, cid: csq.citations_name_any(db, uuids),
    "rewrite_citations_naming": lambda db, ids, uuids, cid: csq.rewrite_citations_naming(db, uuids),
    "scrub_citation_chunk": lambda db, ids, uuids, cid: csq.scrub_citation_chunk(db, uuids),
    "rewrite_orphaned_citations": lambda db, ids, uuids, cid: csq.rewrite_orphaned_citations(db),
    "get_conversation": lambda db, ids, uuids, cid: ceq.get_conversation(db, cid),
    "speaker_facts_rows": lambda db, ids, uuids, cid: speaker_facts_rows(db, MediaFile.id.in_(ids)),
}
ONE_STATEMENT = {
    "scope_map_rows",
    "scope_map_rows_digest_only",
    "facts_and_keyphrases",
    "digests_by_file",
    "scan_rows_by_file",
    "languages_of_files",
}


def _world(db: Any, user_id: int) -> tuple[list[int], list[str], int]:
    rows = db.execute(
        text("SELECT id, uuid FROM media_file WHERE user_id = :u ORDER BY id LIMIT 20"),
        {"u": user_id},
    ).all()
    conversation = int(db.execute(text("SELECT min(id) FROM chat_conversation")).scalar_one())
    return [int(r[0]) for r in rows], [str(r[1]) for r in rows], conversation


@pytest.mark.parametrize("name", list(CASES))
def test_each_chat_statement_plans_without_a_big_table_scan(seed_session, seed_handle, name):
    db = seed_session
    ids, uuids, cid = _world(db, seed_handle["big_a"])
    statements = capture(db, lambda: CASES[name](db, ids, uuids, cid))
    assert statements, "the call issued no statement"
    if name in ONE_STATEMENT:
        assert len(statements) == 1
    if name in FULL_SCANS:
        return
    for statement in statements:
        assert_no_seq_scan(app_explain(db, statement, analyze=True), BIG_TABLES)


def test_a_roster_for_several_candidates_is_one_union_statement(seed_session, seed_handle):
    db = seed_session
    owner = seed_handle["big_a"]
    statements = capture(
        db,
        lambda: build_candidate_roster(
            db, owner, ["suggested 1", "speaker 00", "nobody here"], organization_id=UNSCOPED
        ),
    )
    unions = [s for s in statements if " AS candidate" in s.statement]
    assert len(unions) == 1, [s.statement[:80] for s in statements]


def test_the_candidate_union_plans_through_the_accessible_files_index(seed_session, seed_handle):
    db = seed_session
    owner = seed_handle["big_a"]
    accessible = PermissionService.get_accessible_file_ids_subquery(
        db, owner, organization_id=UNSCOPED
    )
    statements = capture(
        db,
        lambda: srq.candidate_speaker_rows(
            db, PrivacyView(db), accessible, None, ["suggested 1", "speaker 00"], 200
        ),
    )
    unions = [s for s in statements if " AS candidate" in s.statement]
    assert len(unions) == 1
    app_explain(db, unions[0], analyze=True)  # plans, with no JIT and no spill
