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
from functools import partial
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from app_plan import index_scans
from app_plan import render

from app.models.speaker import Speaker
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


def _unserved(db, call: Callable[[], Any]) -> list[str]:
    """The plans of ``call`` that read no index; a sequential scan fails with its plan."""
    plans = _plans(db, call, forced=True)
    for plan in plans:
        assert_no_seq_scan(plan)
    return [render(p) for p in plans if not index_scans(p)]


#: name -> call(db): every lookup by key an operator script makes.
KEYED_CALLS: dict[str, Callable[[Any], Any]] = {
    "find_file_by_uuid": lambda db: inj_q.find_file_by_uuid(db, _UUID),
    "has_segments": lambda db: inj_q.has_segments(db, 1),
    "count_segments": lambda db: inj_q.count_segments(db, 1),
    "is_protected_file": lambda db: inj_q.is_protected_file(db, 1),
    "injected_files": lambda db: purge_q.injected_files(db, 1, "demo", ""),
    "speakers_by_id": lambda db: demo_export_q.speakers_by_id(db, 1),
    "demo_ordered_segments": lambda db: demo_export_q.ordered_segments(db, 1),
    "speakers_named": lambda db: demo_q.speakers_named(db, 1, ["SPEAKER_00"]),
    "get_media_file": lambda db: demo_q.get_media_file(db, 1),
    "media_id_by_uuid": lambda db: demo_q.media_id_by_uuid(db, str(_UUID)),
    "count_user_files": lambda db: demo_q.count_user_files(db, 1),
    "bench_ordered_segments": lambda db: bench_q.ordered_segments(db, 1),
    "verify_ordered_segments": lambda db: verify_q.ordered_segments(db, 1),
    "find_media_file": lambda db: verify_q.find_media_file(db, 1),
    "protected_ids": lambda db: split_q.protected_ids(db, [1, 2]),
}

#: name -> call(db): the writes by primary key.
WRITE_CALLS: dict[str, Callable[[Any], Any]] = {
    "set_upload_facts": lambda db: demo_q.set_upload_facts(
        db, 1, filename="a.wav", content_type="audio/wav", file_size=1
    ),
    "repoint_unprotected": lambda db: split_q.repoint_unprotected(db, 1, "k"),
}

#: name -> call(db): the whole-table reads (a count, "the longest file", "any user", an anti-join).
SCAN_CALLS: dict[str, Callable[[Any], Any]] = {
    "speakers_to_match": lambda db: batch_q.speakers_to_match(db),
    "still_unprotected": lambda db: batch_q.still_unprotected(db, Speaker(id=1)),
    "count_speaker_matches": lambda db: batch_q.count_speaker_matches(db),
    "longest_completed_file": lambda db: bench_q.longest_completed_file(db),
    "first_user": lambda db: verify_q.first_user(db),
    "count_pending_redactions": lambda db: demo_q.count_pending_redactions(db),
    "newest_completed_file": lambda db: demo_export_q.newest_completed_file(db, {"a", "b"}),
}


def test_lookups_by_key_use_an_index(db_session):
    unserved = {
        name: _unserved(db_session, partial(call, db_session)) for name, call in KEYED_CALLS.items()
    }
    assert unserved == {name: [] for name in KEYED_CALLS}


def test_the_name_and_owner_read_uses_the_primary_key(db_session, normal_user):
    media_file = make_file(db_session, normal_user)
    unserved = _unserved(db_session, lambda: split_q.filename_and_owner(db_session, media_file.id))
    assert unserved == []


def test_a_write_by_key_uses_the_primary_key(db_session):
    unserved = {
        name: _unserved(db_session, partial(call, db_session)) for name, call in WRITE_CALLS.items()
    }
    assert unserved == {name: [] for name in WRITE_CALLS}


def test_maintenance_scans_compile_without_jit_or_spill(db_session):
    """Whole-table reads by design: operator tooling, never a request path."""
    planned = {
        name: len(_plans(db_session, partial(call, db_session), forced=False))
        for name, call in SCAN_CALLS.items()
    }
    assert min(planned.values()) >= 1, planned
