"""Every statement the operator scripts' ``*_queries.py`` modules issue is planned. Needs Postgres.

Each call is captured with its parameters and EXPLAINed as the request role (``tests/app_plan.py``).
A lookup by key must be served by an index (``forced``: ``enable_seqscan = off`` and no sequential
scan left). The maintenance reads that scan a whole table by design (a count, "the longest file",
"any user", an anti-join over every speaker) run in the planner's natural mode: the plan must still
compile without JIT or an on-disk spill, and the test names them so a new unbounded read is a
visible decision. Every test is rolled back.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from app_plan import index_scans

from app.scripts import batch_speaker_matching_queries as batch_q
from app.scripts import benchmark_redaction_queries as bench_q
from app.scripts import split_shared_storage_paths_queries as split_q
from app.scripts import verify_redaction_queries as verify_q
from app.scripts.corpus_injection import injector_queries as inj_q
from app.scripts.corpus_injection import purge_queries as purge_q
from app.scripts.demo_seed import export_queries as demo_export_q
from app.scripts.demo_seed import queries as demo_q
from tests.fixtures.tag_world import make_file

pytestmark = pytest.mark.unit

_UUID = uuid.UUID(int=1)


def _plans(db, call: Callable[[], Any], *, forced: bool) -> list[dict[str, Any]]:
    captured = capture(db, call)
    assert captured, "the query function issued no statement"
    return [app_explain(db, c, forced=forced) for c in captured]


def _served_by_index(db, call: Callable[[], Any]) -> bool:
    """Whether every statement of ``call`` reads an index and none scans a table sequentially."""
    plans = _plans(db, call, forced=True)
    for plan in plans:
        assert_no_seq_scan(plan)
    return all(index_scans(p) for p in plans)


def test_lookups_by_key_use_an_index(db_session):
    db = db_session
    for call in (
        lambda: inj_q.find_file_by_uuid(db, _UUID),
        lambda: inj_q.has_segments(db, 1),
        lambda: inj_q.count_segments(db, 1),
        lambda: inj_q.is_protected_file(db, 1),
        lambda: purge_q.injected_files(db, 1, "demo", ""),
        lambda: demo_export_q.speakers_by_id(db, 1),
        lambda: demo_export_q.ordered_segments(db, 1),
        lambda: demo_q.speakers_named(db, 1, ["SPEAKER_00"]),
        lambda: demo_q.get_media_file(db, 1),
        lambda: demo_q.media_id_by_uuid(db, str(_UUID)),
        lambda: demo_q.count_user_files(db, 1),
        lambda: bench_q.ordered_segments(db, 1),
        lambda: verify_q.ordered_segments(db, 1),
        lambda: verify_q.find_media_file(db, 1),
        lambda: split_q.protected_ids(db, [1, 2]),
    ):
        assert _served_by_index(db, call)


def test_the_name_and_owner_read_uses_the_primary_key(db_session, normal_user):
    media_file = make_file(db_session, normal_user)
    assert _served_by_index(
        db_session, lambda: split_q.filename_and_owner(db_session, media_file.id)
    )


def test_a_write_by_key_uses_the_primary_key(db_session):
    assert _served_by_index(
        db_session,
        lambda: demo_q.set_upload_facts(
            db_session, 1, filename="a.wav", content_type="audio/wav", file_size=1
        ),
    )
    assert _served_by_index(db_session, lambda: split_q.repoint_unprotected(db_session, 1, "k"))


def test_maintenance_scans_compile_without_jit_or_spill(db_session):
    """Whole-table reads by design: operator tooling, never a request path."""
    db = db_session
    for call in (
        lambda: batch_q.speakers_to_match(db),
        lambda: batch_q.still_unprotected(db, type("S", (), {"id": 1})()),
        lambda: batch_q.count_speaker_matches(db),
        lambda: bench_q.longest_completed_file(db),
        lambda: verify_q.first_user(db),
        lambda: demo_q.count_pending_redactions(db),
        lambda: demo_export_q.newest_completed_file(db, {"a", "b"}),
    ):
        assert _plans(db, call, forced=False)
