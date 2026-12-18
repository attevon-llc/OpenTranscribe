"""Plans of the speaker-matching row reads (``match_row_queries``)."""

from __future__ import annotations

import pytest
from app_plan import capture

from app.services.speaker_matching import match_row_queries as q
from tests.unit.speakers._world import build_world
from tests.unit.tags._plans import assert_indexed

pytestmark = pytest.mark.unit


def test_the_reads_return_what_the_world_holds(db_session, normal_user):
    w = build_world(db_session, normal_user)
    profile_id, a, b, file_id = w.profile.id, w.speaker_a.id, w.speaker_b.id, w.file.id
    a_uuid, profile_uuid = str(w.speaker_a.uuid), str(w.profile.uuid)

    assert q.profile_member_count(db_session, profile_id) == 1
    assert q.existing_speaker_ids(db_session, [a, b, 999999]) == {a, b}
    row = q.speaker_file_row(db_session, a)
    assert row is not None and int(row[0]) == file_id and row[2] is None
    assert q.speaker_file_row(db_session, 999999) is None
    tenant = q.profile_tenant_and_uuid(db_session, profile_id)
    assert tenant is not None and tenant[0] is None and str(tenant[1]) == profile_uuid
    assert str(q.speaker_uuid(db_session, a)) == a_uuid
    occurrences = q.profile_occurrence_speakers(
        db_session, profile_id, normal_user.id, None, include_quarantined=False
    )
    assert [s.id for s in occurrences] == [a]
    assert (
        q.profile_occurrence_speakers(
            db_session, profile_id, normal_user.id, 999999, include_quarantined=False
        )
        == []
    )


def test_the_reads_are_served_by_indexes(db_session, normal_user):
    w = build_world(db_session, normal_user)
    profile_id, a, b = w.profile.id, w.speaker_a.id, w.speaker_b.id
    user_id = normal_user.id
    calls = [
        lambda: q.profile_member_count(db_session, profile_id),
        lambda: q.existing_speaker_ids(db_session, [a, b]),
        lambda: q.speaker_file_row(db_session, a),
        lambda: q.profile_tenant_and_uuid(db_session, profile_id),
        lambda: q.speaker_uuid(db_session, a),
        lambda: q.profile_occurrence_speakers(
            db_session, profile_id, user_id, None, include_quarantined=False
        ),
    ]
    for call in calls:
        assert_indexed(db_session, capture(db_session, call))
