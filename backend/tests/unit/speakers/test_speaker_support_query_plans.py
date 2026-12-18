"""Plans, statement counts and results of the remaining speaker query modules."""

from __future__ import annotations

import pytest
from app_plan import capture
from sqlalchemy import select

from app.models.prompt import UserSetting
from app.models.speaker import Speaker
from app.models.speaker import SpeakerCannotLink
from app.models.speaker import SpeakerCorrectionCarryover
from app.models.speaker import SpeakerProfileBlacklist
from app.models.transcript_segment import TranscriptSegment
from app.services.holds.hold_guard import unheld_file_ids
from app.services.speakers import speaker_correction_queries as corr
from app.services.speakers import speaker_identity_history_queries as hist
from app.services.speakers import speaker_label_queries as labels
from app.services.speakers import speaker_lookup_queries as look
from app.services.speakers import speaker_profile_rename_queries as rename
from app.services.speakers import speaker_profile_write_queries as pwrite
from app.services.speakers import speaker_provenance_queries as prov
from app.services.speakers import voiceprint_orphan_queries as orphan
from tests.unit.speakers._world import build_world
from tests.unit.tags._plans import assert_indexed

pytestmark = pytest.mark.unit


def _world(db, owner):
    w = build_world(db, owner)
    db.add(SpeakerProfileBlacklist(speaker_id=w.speaker_b.id, profile_id=w.profile.id, reason="t"))
    db.add(
        SpeakerCannotLink(speaker_id=w.speaker_b.id, cannot_link_speaker_id=w.loner.id, reason="t")
    )
    db.add(
        TranscriptSegment(
            media_file_id=w.file.id,
            speaker_id=w.speaker_a.id,
            start_time=0.0,
            end_time=2.0,
            text="x",
        )
    )
    db.add(UserSetting(user_id=owner.id, setting_key="plan.key", setting_value="v"))
    db.add(
        SpeakerCorrectionCarryover(
            media_file_id=w.file.id, profile_id=w.profile.id, spans=[[0.0, 1.0]], reason="t"
        )
    )
    db.commit()
    return w, {
        "user": owner.id,
        "profile": w.profile.id,
        "a": w.speaker_a.id,
        "b": w.speaker_b.id,
        "loner": w.loner.id,
        "file": w.file.id,
        "file_uuid": str(w.file.uuid),
    }


def test_the_lookups_return_what_the_world_holds(db_session, normal_user):
    _w, i = _world(db_session, normal_user)

    assert look.file_organization_ids(db_session, [i["file"]]) == {i["file"]: None}
    assert look.file_owner_and_organization(db_session, i["file"]) == (i["user"], None)
    assert look.file_owner_and_organization(db_session, 999999) is None
    assert look.file_uuids_by_id(db_session, [i["file"]]) == {i["file"]: i["file_uuid"]}
    assert look.user_setting_values(db_session, i["user"], ["plan.key", "absent"]) == {
        "plan.key": "v"
    }
    found = look.profile_by_id(db_session, i["profile"])
    assert found is not None and found.id == i["profile"]
    assert look.profile_name(db_session, i["profile"]) == "Plan Person"
    assert look.profile_name_and_uuid(db_session, i["profile"])[0] == "Plan Person"


def test_the_correction_reads_return_what_the_world_holds(db_session, normal_user):
    _w, i = _world(db_session, normal_user)

    assert corr.segment_spans(db_session, i["file"]) == [(i["a"], 0.0, 2.0)]
    assert corr.file_speaker_ids(db_session, i["file"]) == {i["a"], i["b"]}
    assert corr.blacklist_rows(db_session, [i["b"]]) == [(i["b"], i["profile"], "t")]
    assert corr.cannot_link_rows(db_session, [i["loner"]]) == [(i["b"], i["loner"], "t")]
    assert len(corr.carryover_rows(db_session, i["file"])) == 1


def test_the_rename_reads_split_held_from_unheld_members(db_session, normal_user):
    _w, i = _world(db_session, normal_user)

    members = rename.profile_members_on_files(
        db_session, i["profile"], i["user"], None, unheld_file_ids()
    )
    assert [m.id for m in members] == [i["a"]]
    assert (
        rename.profile_members_on_files(db_session, i["profile"], None, 999999, unheld_file_ids())
        == []
    )
    assert rename.held_member_count(db_session, i["profile"]) == 0


def test_the_history_reads_return_what_the_world_holds(db_session, normal_user):
    _w, i = _world(db_session, normal_user)

    written = hist.insert_bulk_events(
        db_session,
        [i["a"], i["b"]],
        kind="rename",
        user_id=i["user"],
        origin="plan",
        detail={"origin": "plan"},
    )
    events = hist.recent_events(db_session, i["a"], include_voiceprint=False, limit=10)

    assert written == 2 and "plan" in {e.origin for e in events}
    assert hist.profile_refs(db_session, [i["profile"]])[i["profile"]]["name"] == "Plan Person"
    assert hist.file_owner_row(db_session, i["file"])[0] == i["user"]
    assert (
        hist.delete_voiceprint_events(db_session, select(Speaker.id).where(Speaker.id == i["a"]))
        == 0
    )


def test_the_stale_label_reads_group_a_batch_in_one_statement(db_session, normal_user):
    w, i = _world(db_session, normal_user)
    w.speaker_b.suggested_name = "Guess"
    w.speaker_b.confidence = 0.9
    db_session.commit()

    files = labels.files_with_stale_speaker_labels(db_session, 0, 10)
    grouped = capture(
        db_session,
        lambda: labels.stale_label_speakers_by_file(db_session, [i["file"], i["file"] + 1000]),
    )

    assert [int(f[0]) for f in files] == [i["file"]]
    assert len(grouped) == 1


def test_the_provenance_reads_return_what_the_world_holds(db_session, normal_user):
    _w, i = _world(db_session, normal_user)

    assert prov.erasure_subjects(db_session, [i["user"]]) == []
    assert prov.actor_names(db_session, [i["user"]])[i["user"]]["name"]
    assert prov.file_access_rows(db_session, [i["file"]])[i["file"]][0] == i["user"]


def test_the_orphan_sweep_reads_every_uuid_through_keyset_pages(
    db_session, normal_user, monkeypatch
):
    _w, i = _world(db_session, normal_user)
    monkeypatch.setattr(orphan, "PAGE_SIZE", 2)
    expected = {str(u) for (u,) in db_session.query(Speaker.uuid)}

    statements = capture(db_session, lambda: orphan.speaker_uuids(db_session))

    assert orphan.speaker_uuids(db_session) == expected and len(expected) >= 3
    assert len(statements) == -(-len(expected) // 2)
    assert str(_w.profile.uuid) in orphan.profile_uuids(db_session)
    assert str(_w.cluster.uuid) in orphan.cluster_uuids(db_session)


def test_the_remaining_reads_are_served_by_indexes(db_session, normal_user):
    _w, i = _world(db_session, normal_user)
    calls = [
        lambda: look.file_organization_ids(db_session, [i["file"]]),
        lambda: look.file_owner_and_organization(db_session, i["file"]),
        lambda: look.file_uuids_by_id(db_session, [i["file"]]),
        lambda: look.user_setting_values(db_session, i["user"], ["plan.key"]),
        lambda: look.profile_by_id(db_session, i["profile"]),
        lambda: look.profile_name(db_session, i["profile"]),
        lambda: look.profile_name_and_uuid(db_session, i["profile"]),
        lambda: corr.segment_spans(db_session, i["file"]),
        lambda: corr.file_speaker_ids(db_session, i["file"]),
        lambda: corr.blacklist_rows(db_session, [i["b"]]),
        lambda: corr.cannot_link_rows(db_session, [i["b"]]),
        lambda: corr.carryover_rows(db_session, i["file"]),
        lambda: rename.profile_members_on_files(
            db_session, i["profile"], i["user"], None, unheld_file_ids()
        ),
        lambda: rename.held_member_count(db_session, i["profile"]),
        lambda: pwrite.profile_for_update(db_session, i["profile"]),
        lambda: pwrite.stamp_last_interaction(db_session, [i["profile"]]),
        lambda: hist.recent_events(db_session, i["a"], include_voiceprint=True, limit=5),
        lambda: hist.profile_refs(db_session, [i["profile"]]),
        lambda: hist.file_owner_row(db_session, i["file"]),
        lambda: labels.stale_label_speakers_by_file(db_session, [i["file"]]),
        lambda: prov.erasure_subjects(db_session, [i["user"]]),
        lambda: prov.actor_names(db_session, [i["user"]]),
        lambda: prov.file_access_rows(db_session, [i["file"]]),
    ]
    for call in calls:
        assert_indexed(db_session, capture(db_session, call))
