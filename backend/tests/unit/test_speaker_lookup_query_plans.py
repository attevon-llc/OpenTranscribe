"""The speaker endpoints' row lookups are keyed reads on a library-sized world.

``app/services/speakers/speaker_lookup_queries.py`` (it was ``speaker_lookups.py``, outside the
repository layer) answers one speaker, profile, file or match at a time. On
``plan_worlds.LIBRARY_SEED`` (500,000 speakers, 50,000 files, 100,000 segments, statistics
included) each lookup must read the row by its key: never a sequential scan of a big table,
and at most a handful of rows at any node. Natural mode, as the request role (``app_plan``).
Needs Postgres.

The profile-link read is proven to fail without its index (``index-dropped``, dropped inside the
test's rolled-back transaction): a primary key cannot be dropped under its foreign keys.
"""

from __future__ import annotations

from typing import Any

import plan_worlds as pw
import pytest
from app_plan import Captured
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from app_plan import explain_last
from app_plan import render
from app_plan import rows_read
from app_plan import scanned
from plan_worlds import LIBRARY_SEED
from plan_worlds import index_names_read
from plan_worlds import indexes_led_by
from sqlalchemy import text

from app.models.speaker import SpeakerProfile
from app.services.access.permission_queries import org_scope_pred
from app.services.speakers import speaker_lookup_queries as look

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED

BIG_TABLES = ("media_file", "transcript_segment", "speaker", "chat_message", "user")
POINT = 10


def _plan(db, call) -> dict[str, Any]:
    plan: dict[str, Any] = explain_last(db, call, analyze=True)
    assert_no_seq_scan(plan, BIG_TABLES)
    return plan


def _point(db, call, table: str, column: str) -> dict[str, Any]:
    """A point read of ``table`` through an index led by ``column``."""
    plan = _plan(db, call)
    names = indexes_led_by(db, table, column)
    assert index_names_read(plan) & names, f"none of {sorted(names)} read\n{render(plan)}"
    assert scanned(plan) < POINT, render(plan)
    return plan


def _one(db, sql: str, **params) -> Any:
    return db.execute(text(sql), params).scalar_one()


def _a_linked_speaker(db, owner: int) -> tuple[int, int, int]:
    """``(speaker, its file, its profile)``: a profile-linked speaker of ``owner``."""
    row = db.execute(
        text(
            "SELECT id, media_file_id, profile_id FROM speaker WHERE user_id = :o "
            "AND profile_id IS NOT NULL ORDER BY id LIMIT 1"
        ),
        {"o": owner},
    ).one()
    return int(row[0]), int(row[1]), int(row[2])


def test_a_speaker_and_its_file_are_primary_key_reads(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    speaker, file_id, _profile = _a_linked_speaker(db, h["big_a"])
    other = speaker + 1

    found = look.speaker_by_id(db, speaker)
    assert found is not None and found.id == speaker
    _point(db, lambda: look.speaker_by_id(db, speaker), "speaker", "id")
    assert set(look.speakers_by_id(db, [speaker, other])) == {speaker, other}
    _point(db, lambda: look.speakers_by_id(db, [speaker, other]), "speaker", "id")
    assert look.speaker_file_id(db, speaker) == file_id
    _point(db, lambda: look.speaker_file_id(db, speaker), "speaker", "id")

    filename = _one(db, "SELECT filename FROM media_file WHERE id = :f", f=file_id)
    uuid = _one(db, "SELECT uuid FROM media_file WHERE id = :f", f=file_id)
    assert look.file_filename(db, file_id) == filename
    _point(db, lambda: look.file_filename(db, file_id), "media_file", "id")
    assert look.file_uuid(db, file_id) == str(uuid)
    _point(db, lambda: look.file_uuid(db, file_id), "media_file", "id")


def test_a_profile_and_its_owners_names_are_keyed_reads(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me = h["big_a"]
    _speaker, _file, profile = _a_linked_speaker(db, me)
    name, uuid, tenant = db.execute(
        text("SELECT name, uuid, organization_id FROM speaker_profile WHERE id = :p"),
        {"p": profile},
    ).one()
    assert tenant == h["org_a"]  # control: a heavy owner's profiles are their tenant's

    found = look.profile_by_id(db, profile)
    assert found is not None and found.id == profile
    _plan(db, lambda: look.profile_by_id(db, profile))
    assert look.profile_uuid(db, profile) == str(uuid)
    _plan(db, lambda: look.profile_uuid(db, profile))

    scope = org_scope_pred(SpeakerProfile.organization_id, tenant)
    owned = look.owned_profile_in_scope(db, profile, me, scope)
    assert owned is not None and owned.id == profile
    assert look.owned_profile_in_scope(db, profile, h["big_b"], scope) is None
    _plan(db, lambda: look.owned_profile_in_scope(db, profile, me, scope))

    exact = look.profile_by_exact_name(db, me, name, tenant)
    assert exact is not None and exact.id == profile
    assert look.profile_by_exact_name(db, me, name, tenant, excluding_profile_id=profile) is None
    _plan(db, lambda: look.profile_by_exact_name(db, me, name, tenant))
    pattern = look.profile_by_name_pattern(db, me, name.upper(), tenant)
    assert pattern is not None and pattern.id == profile
    _plan(db, lambda: look.profile_by_name_pattern(db, me, name.upper(), tenant))
    assert look.profile_id_by_lowercased_name(db, me, name.lower(), tenant) == profile
    _plan(db, lambda: look.profile_id_by_lowercased_name(db, me, name.lower(), tenant))

    mine = look.profile_named_like(db, name, accessible_profile_ids=None, user_id=me)
    assert mine is not None and mine.user_id == me
    _plan(db, lambda: look.profile_named_like(db, name, accessible_profile_ids=None, user_id=me))
    assert (
        look.profile_named_like(db, name, accessible_profile_ids=[profile], user_id=h["big_b"])
        is not None
    )


@pytest.mark.parametrize("dropped", [False, True], ids=["indexed", "index-dropped"])
def test_a_profiles_labels_are_read_through_the_profile_link(seed_session, seed_handle, dropped):
    """``speaker_labels_for_profile``: a profile holds a few speakers of 500,000.

    The negative case drops the indexes led by ``speaker.profile_id`` inside the test's
    transaction (rolled back): the same assertions must then fail.
    """
    db, h = seed_session, seed_handle
    _speaker, _file, profile = _a_linked_speaker(db, h["big_a"])
    linked = _one(db, "SELECT count(*) FROM speaker WHERE profile_id = :p", p=profile)
    assert len(look.speaker_labels_for_profile(db, profile)) == linked > 0
    led = indexes_led_by(db, "speaker", "profile_id")

    def check() -> None:
        plan = _plan(db, lambda: look.speaker_labels_for_profile(db, profile))
        assert index_names_read(plan) & led, f"none of {sorted(led)} read\n{render(plan)}"
        assert rows_read(plan, "speaker") <= 2 * linked, render(plan)

    if not dropped:
        check()
        return
    for index in sorted(led):
        db.execute(text(f'DROP INDEX "{index}"'))
    with pytest.raises(AssertionError, match="none of|sequential scan"):
        check()


def test_the_clusters_holding_a_speaker_are_read_by_the_speaker(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    cluster = h["cluster_a"]
    profile, speaker = db.execute(
        text(
            "SELECT c.promoted_to_profile_id, min(m.speaker_id) FROM speaker_cluster c "
            "JOIN speaker_cluster_member m ON m.cluster_id = c.id WHERE c.id = :c "
            "GROUP BY c.promoted_to_profile_id"
        ),
        {"c": cluster},
    ).one()

    assert [c.id for c in look.clusters_promoted_to_holding(db, profile, speaker)] == [cluster]
    plan = _plan(db, lambda: look.clusters_promoted_to_holding(db, profile, speaker))
    assert scanned(plan) < POINT, render(plan)


def test_a_stored_match_is_read_by_its_pair(seed_session, seed_handle):
    from app.models.speaker import SpeakerMatch

    db, h = seed_session, seed_handle
    lo, hi = sorted(
        int(r[0])
        for r in db.execute(
            text("SELECT id FROM speaker WHERE user_id = :o ORDER BY id LIMIT 2"),
            {"o": h["big_a"]},
        )
    )
    match = SpeakerMatch(speaker1_id=lo, speaker2_id=hi, confidence=0.8)
    db.add(match)
    db.flush()

    assert look.speaker_match_for_pair(db, lo, hi) is match
    assert look.speaker_match_for_pair(db, hi, lo) is None
    _plan(db, lambda: look.speaker_match_for_pair(db, lo, hi))


def test_moving_a_speakers_segments_reads_only_that_speakers_segments(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    src, dst = (
        int(r[0])
        for r in db.execute(
            text(
                "SELECT DISTINCT speaker_id FROM transcript_segment s JOIN media_file f "
                "ON f.id = s.media_file_id WHERE f.user_id = :o ORDER BY 1 LIMIT 2"
            ),
            {"o": h["big_a"]},
        )
    )
    moved = _one(db, "SELECT count(*) FROM transcript_segment WHERE speaker_id = :s", s=src)

    savepoint = db.begin_nested()
    try:
        captured: list[Captured] = capture(
            db, lambda: look.reassign_transcript_segments(db, src, dst)
        )
    finally:
        savepoint.rollback()
    (update,) = captured
    plan = app_explain(db, update, analyze=True)
    assert_no_seq_scan(plan, BIG_TABLES)
    led = indexes_led_by(db, "transcript_segment", "speaker_id")
    assert index_names_read(plan) & led, render(plan)
    assert rows_read(plan, "transcript_segment") <= 2 * moved, render(plan)

    look.reassign_transcript_segments(db, src, dst)
    assert _one(db, "SELECT count(*) FROM transcript_segment WHERE speaker_id = :s", s=src) == 0
    assert moved == pw.SEGMENTS_PER_FILE // pw.SPEAKERS_PER_FILE
