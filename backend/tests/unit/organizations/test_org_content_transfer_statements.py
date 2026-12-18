"""The content transfer issues a fixed handful of statements, never one per table or per row.

``app_plan.capture`` lists every statement a call really ran (``tests/app_plan.py``). Before the
set-based rewrite ``has_org_content`` ran up to ten probes, ``_move_file_rows`` one select per
table and chunk, and a unique-name conflict re-ran one UPDATE per row. The plans are read with
``explain_last(forced=True)``: a table still scanned sequentially has no usable index.
"""

from __future__ import annotations

import math

import pytest
from app_plan import assert_no_seq_scan
from app_plan import capture
from app_plan import explain_last

from app.models.speaker import SpeakerProfile
from app.services.organizations import org_content_transfer as oct_
from app.services.organizations import org_content_transfer_queries as tq

pytestmark = pytest.mark.unit


def test_has_org_content_is_one_statement_and_still_answers(gov):
    db = gov.db

    assert oct_.has_org_content(db, gov.org.id, gov.alice.id) is False
    gov.collection(gov.alice)
    db.flush()

    assert oct_.has_org_content(db, gov.org.id, gov.alice.id) is True
    assert len(capture(db, lambda: oct_.has_org_content(db, gov.org.id, gov.alice.id))) == 1
    plan = explain_last(
        db, lambda: tq.has_org_content(db, gov.org.id, gov.alice.id, oct_._TABLES), forced=True
    )
    assert_no_seq_scan(plan)


def test_owned_ids_come_back_in_one_statement_for_every_table(gov):
    db = gov.db
    profile = SpeakerProfile(name="Dana", user_id=gov.alice.id, organization_id=gov.org.id)
    mine = gov.file(gov.alice)
    gov.collection(gov.alice)
    db.add(profile)
    db.flush()

    owned = tq.org_row_ids(db, oct_._TABLES, gov.org.id, gov.alice.id)
    by_file = tq.file_row_ids(db, oct_._FILE_TABLES, [mine.id], gov.alice.id)

    assert owned["speaker_profiles"] == [profile.id]
    assert len(owned["collections"]) == 1
    assert set(by_file) == {"speakers", "topic_suggestions", "tasks"}
    assert len(capture(db, lambda: tq.org_row_ids(db, oct_._TABLES, gov.org.id, gov.alice.id))) == 1
    assert (
        len(capture(db, lambda: tq.file_row_ids(db, oct_._FILE_TABLES, [mine.id], gov.alice.id)))
        == 1
    )
    assert tq.file_row_ids(db, oct_._FILE_TABLES, [], gov.alice.id) == {
        "speakers": [],
        "topic_suggestions": [],
        "tasks": [],
    }
    assert_no_seq_scan(
        explain_last(
            db, lambda: tq.org_row_ids(db, oct_._TABLES, gov.org.id, gov.alice.id), forced=True
        ),
        ["speaker_profile", "collection", "tag"],
    )
    assert_no_seq_scan(
        explain_last(
            db, lambda: tq.file_row_ids(db, oct_._FILE_TABLES, [mine.id], gov.alice.id), forced=True
        ),
        ["speaker", "topic_suggestion"],
    )


def test_files_and_the_moved_rows_read_through_indexes(gov):
    db = gov.db
    held = gov.file(gov.alice)
    gov.file(gov.alice)
    profile = SpeakerProfile(name="Eli", user_id=gov.admin.id, organization_id=gov.org.id)
    db.add(profile)
    db.flush()

    assert len(tq.movable_file_ids(db, gov.org.id, gov.alice.id)) == 2
    assert tq.count_held_files(db, gov.org.id, gov.alice.id) == 0
    assert tq.profile_ids_of(db, [profile.id], gov.admin.id) == [profile.id]
    assert tq.profile_ids_of(db, [profile.id], gov.alice.id) == []
    assert tq.cluster_uuids_of(db, [], gov.admin.id) == []
    assert tq.active_admin_ids(db, gov.org.id, excluding=gov.alice.id) == [gov.admin.id]
    del held
    for call, tables in (
        (lambda: tq.movable_file_ids(db, gov.org.id, gov.alice.id), "media_file"),
        (lambda: tq.count_held_files(db, gov.org.id, gov.alice.id), "media_file"),
        (lambda: tq.profile_ids_of(db, [profile.id], gov.admin.id), "speaker_profile"),
        (lambda: tq.cluster_uuids_of(db, [1], gov.admin.id), "speaker_cluster"),
        (
            lambda: tq.active_admin_ids(db, gov.org.id, excluding=gov.alice.id),
            "organization_membership",
        ),
    ):
        assert_no_seq_scan(explain_last(db, call, forced=True), tables)


def test_reown_is_one_update_by_primary_key(gov):
    db = gov.db
    profile = SpeakerProfile(name="Fay", user_id=gov.alice.id, organization_id=gov.org.id)
    db.add(profile)
    db.flush()

    plan = explain_last(
        db,
        lambda: tq.reown_rows(db, SpeakerProfile, "user_id", [profile.id], gov.admin.id),
        forced=True,
    )
    assert_no_seq_scan(plan, "speaker_profile")
    tq.reown_rows(db, SpeakerProfile, "user_id", [profile.id], gov.admin.id)
    db.expire_all()
    assert profile.user_id == gov.admin.id


def test_a_name_conflict_costs_a_logarithmic_number_of_updates(gov):
    """64 rows, one colliding name: bisection, not one UPDATE per row (the old fallback)."""
    db = gov.db
    db.add(SpeakerProfile(name="clash", user_id=gov.admin.id, organization_id=gov.org.id))
    rows = [
        SpeakerProfile(
            name="clash" if i == 37 else f"p{i}", user_id=gov.alice.id, organization_id=gov.org.id
        )
        for i in range(64)
    ]
    db.add_all(rows)
    db.flush()
    ids = [r.id for r in rows]

    statements = capture(db, lambda: oct_._move(db, SpeakerProfile, "user_id", ids, gov.admin.id))

    updates = [c for c in statements if c.statement.lstrip().upper().startswith("UPDATE")]
    assert len(updates) <= 2 * math.ceil(math.log2(64)) + 2 < 64
    db.expire_all()
    assert [r.user_id == gov.admin.id for r in rows].count(False) == 1
    assert rows[37].user_id == gov.alice.id
