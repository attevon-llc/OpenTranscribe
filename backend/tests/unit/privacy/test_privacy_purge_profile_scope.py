"""``PurgeScope(kind="profile")``: validation, payload, authorisation and the SQL it selects by.

No database: the selection is checked by compiling the statements (PostgreSQL dialect). The
end-to-end deletion is ``tests/integration/test_profile_delete_every_copy.py`` (wave run).
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.speaker import SpeakerCluster
from app.models.speaker import SpeakerProfile
from app.services.privacy import purge
from app.services.privacy import purge_scope
from app.services.privacy.purge_file_guard import scope_protection
from app.services.privacy.purge_scope import PurgeScope
from app.services.privacy.purge_voiceprints_queries import not_in_scope

DB: Any = None
PROFILE_UUID = "11111111-1111-4111-8111-111111111111"


def _scope(**kwargs) -> PurgeScope:
    base = {"kind": "profile", "profile_ids": (4,), "profile_uuids": (PROFILE_UUID,)}
    return PurgeScope(**{**base, **kwargs})


def _sql(clauses) -> str:
    stmt = select(1).where(*clauses) if isinstance(clauses, list) else select(1).where(clauses)
    return str(stmt.compile(dialect=postgresql.dialect()))


def test_a_profile_scope_needs_a_profile():
    with pytest.raises(ValueError):
        PurgeScope(kind="profile")
    with pytest.raises(ValueError):
        PurgeScope(kind="profile", speaker_ids=(1,))


def test_only_a_profile_scope_names_profiles_or_speakers():
    for kwargs in (
        {"profile_ids": (1,)},
        {"profile_uuids": (PROFILE_UUID,)},
        {"speaker_ids": (1,)},
    ):
        with pytest.raises(ValueError):
            PurgeScope(kind="user", user_id=1, **kwargs)
    with pytest.raises(ValueError):
        PurgeScope(kind="files", file_ids=(1,), speaker_ids=(1,))


def test_a_profile_scope_may_stamp_the_audit_event_but_names_no_files():
    scope = _scope(organization_id=3, user_id=9)
    assert (scope.organization_id, scope.user_id) == (3, 9)
    with pytest.raises(ValueError):
        _scope(file_ids=(1,))


def test_ids_are_normalised_and_the_payload_round_trips():
    scope = _scope(profile_ids=(9, 4, 9), speaker_ids=(30, 10, 30), organization_id=3)
    assert scope.profile_ids == (4, 9)
    assert scope.speaker_ids == (10, 30)
    assert PurgeScope.from_payload(scope.to_payload()) == scope
    # The pre-existing kinds keep their payload shape.
    assert "speaker_ids" not in PurgeScope(kind="files", file_ids=(1,)).to_payload()


def test_a_payload_without_the_new_keys_still_loads():
    """A pass-2 message queued before this change carries none of them."""
    assert (
        PurgeScope.from_payload({"kind": "user", "organization_id": None, "user_id": 2}).kind
        == "user"
    )


def test_audit_details_count_speakers_and_name_no_person():
    details = _scope(speaker_ids=(1, 2, 3), organization_id=3, user_id=9).audit_details()
    assert details == {
        "kind": "profile",
        "organization_id": 3,
        "user_id": 9,
        "profile_uuids": [PROFILE_UUID],
        "speaker_count": 3,
    }


def test_a_switch_never_authorises_a_profile_purge():
    scope = _scope()
    assert purge.targets_still_enabled(DB, scope, [purge_scope.VOICEPRINTS]) == [
        purge_scope.VOICEPRINTS
    ]


@pytest.mark.parametrize(
    "reason", [purge_scope.WITHDRAWAL, purge_scope.PROFILE_DELETE, purge_scope.RETENTION]
)
def test_the_persons_own_act_or_the_schedule_authorises_it(reason):
    assert (
        purge.targets_still_enabled(DB, _scope(), [purge_scope.VOICEPRINTS], purge_reason=reason)
        == []
    )


def test_an_unknown_reason_is_refused():
    with pytest.raises(ValueError):
        purge.targets_still_enabled(DB, _scope(), [purge_scope.VOICEPRINTS], purge_reason="whim")


def test_speakers_are_selected_by_link_or_snapshot_and_never_from_a_protected_file():
    sql = _sql(_scope(speaker_ids=(10, 11)).speaker_filters())
    assert "speaker.profile_id IN" in sql
    assert "speaker.id = ANY" in sql  # the snapshot: the link is gone once a delete or purge ran
    assert "legal_hold" in sql and "is_quarantined" in sql  # held / quarantined files excluded


def test_without_a_snapshot_only_the_link_selects_speakers():
    sql = _sql(_scope().speaker_filters())
    assert "speaker.profile_id IN" in sql
    assert "speaker.id = ANY" not in sql


def test_a_deleted_profile_is_still_selected_by_its_speaker_snapshot():
    scope = PurgeScope(kind="profile", profile_uuids=(PROFILE_UUID,), speaker_ids=(5,))
    sql = _sql(scope.speaker_filters())
    assert "speaker.id = ANY" in sql and "speaker.profile_id" not in sql
    assert _sql(scope.sql_filters(SpeakerProfile)) == "SELECT 1 \nWHERE false"


def test_the_profile_row_is_selected_by_id_with_no_protected_voice_exemption():
    """The averaged embedding goes even if a held file still shows a speaker of the profile."""
    sql = _sql(_scope().sql_filters(SpeakerProfile))
    assert "speaker_profile.id IN" in sql
    assert "legal_hold" not in sql


def test_files_in_scope_are_those_holding_a_linked_speaker_and_unprotected():
    sql = _sql(_scope().sql_filters(MediaFile))
    assert "media_file.id IN (SELECT speaker.media_file_id" in sql
    assert "legal_hold" in sql


def test_nothing_of_any_other_table_is_selected_by_tenant():
    scope = _scope(organization_id=3, user_id=9)
    assert _sql(scope.tenant_filters(SpeakerProfile)) == "SELECT 1 \nWHERE false"
    assert _sql(scope.sql_filters(SpeakerCluster)) == "SELECT 1 \nWHERE false"


def test_outside_the_scope_means_not_a_linked_speaker():
    """The cluster purge keeps a cluster that also holds an unlinked speaker."""
    sql = _sql(not_in_scope(_scope(speaker_ids=(7,)), Speaker.id))
    assert "NOT (EXISTS" in sql
    assert "speaker_1.profile_id IN" in sql and "speaker_1.id = ANY" in sql


def test_protection_counts_come_from_the_files_holding_a_linked_speaker():
    class Recorder:
        statements: list[str] = []

        def execute(self, statement):
            self.statements.append(str(statement.compile(dialect=postgresql.dialect())))

            class Result:
                @staticmethod
                def scalar_one():
                    return 0

            return Result()

    db: Any = Recorder()
    protection = scope_protection(db, _scope())
    assert not protection.any
    joined = "\n".join(db.statements)
    assert "media_file.id IN (SELECT speaker.media_file_id" in joined
    # A profile scope retains no profile: the profile is the purge's subject.
    assert protection.profiles_retained == 0


@pytest.mark.parametrize("reason", [purge_scope.WITHDRAWAL, purge_scope.PROFILE_DELETE])
def test_a_profile_reason_cannot_exempt_a_tenant_wide_purge(reason):
    """An exemption that fits any scope would let a person skip the switch check for a whole org."""
    with pytest.raises(ValueError):
        purge.targets_still_enabled(
            DB,
            PurgeScope(kind="organization", organization_id=1),
            [purge_scope.VOICEPRINTS],
            purge_reason=reason,
        )
