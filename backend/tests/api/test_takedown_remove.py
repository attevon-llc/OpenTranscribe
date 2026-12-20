"""``POST /api/admin/files/{uuid}/remove``: an upheld takedown ends in deletion (issue #1213).

Real Postgres and the real routes; object storage, OpenSearch and the speaker-aggregate refresh
are stubbed at ``purge_media_file``'s seams, and the audit logger and the object lock are
recorders. Each case would fail without the removal:

* the happy path destroys the file, withdraws the chat answers that drew on it, takes it out of
  the scopes, closes every link as ``removed`` and writes ``admin.file.remove``;
* it needs an ``upheld`` link (an open or contested one, and a file never taken down, are 409);
* another hold (an organization's or the operator's own content hold) refuses it, and nothing
  changes: the takedown's own hold is still on, the chat is untouched;
* a platform takedown outranks an organization, which can remove only its own;
* a destroy that fails puts the takedown's own hold back, and the record of the removal commits in
  the destroy's own transaction (a record that cannot be written keeps the file);
* a release, or a held takedown, that lands while the copies are being destroyed stops the row
  delete (the answer says so, nothing is recorded as removed), a notice recorded in that window is
  closed with the removal, and a hold the takedown did not place is never lifted by it;
* a plain purge of the same recording, after a release, still leaves the chat answer in place.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from unittest.mock import MagicMock

import pytest
from fastapi import status
from fixtures.chat_derived_rows import ANSWER
from fixtures.chat_derived_rows import answer as _answer
from fixtures.chat_derived_rows import assistant_over_http as _assistant
from fixtures.chat_derived_rows import media_file as _file
from fixtures.chat_derived_rows import message_row as _row
from fixtures.chat_derived_rows import scope_of
from fixtures.chat_derived_rows import silence_external_stores

from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.core.enums import TakedownLinkStatus
from app.models.audit_outbox import AuditOutbox
from app.models.content_hold import AUTHORITY_ORGANIZATION
from app.models.content_hold import AUTHORITY_PLATFORM
from app.models.media import MediaFile
from app.models.organization import Organization
from app.models.takedown import TakedownNoticeFile
from app.services.audit import audit_outbox
from app.services.files import file_cleanup_service as fcs
from app.services.holds import content_hold_service as holds
from app.services.takedown import takedown_removal
from app.services.takedown.takedown_authority import TakedownRefusedError
from app.services.takedown.takedown_notice_service import TakedownNoticeError
from app.services.takedown.takedown_notice_service import transition_link
from app.services.takedown.takedown_service import TakedownActor
from app.services.takedown.takedown_service import quarantine_file
from app.services.takedown.takedown_service import release_file

pytestmark = pytest.mark.xdist_group("chat_deleted_source_policy")

UPHELD = TakedownLinkStatus.UPHELD


@pytest.fixture
def db_session(production_txn_session):
    """A session whose ``rollback()`` undoes only the work since the last commit.

    The removal rolls back to release its row lock when it refuses; ``db_session`` would turn
    that into a rollback of the whole test (``tests/fixtures/production_txn.py``).
    """
    return production_txn_session


@pytest.fixture(autouse=True)
def _side_effects(monkeypatch):
    """Stores, owner notices and the corpus cache are not under test."""
    silence_external_stores(monkeypatch)
    monkeypatch.setattr("app.services.chat.retrieval_cache.bump_corpus_version", MagicMock())
    monkeypatch.setattr("app.services.takedown.takedown_service.notify_owner_takedown", MagicMock())
    monkeypatch.setattr("app.services.takedown.takedown_service.notify_owner_release", MagicMock())


@pytest.fixture
def audit(monkeypatch) -> list[dict]:
    """Every audit event the removal wrote: logged at once (refusals) or staged (the record)."""
    seen: list[dict] = []
    fake = MagicMock()
    fake.log.side_effect = lambda **kw: seen.append(kw)
    monkeypatch.setattr("app.services.takedown.takedown_notices.audit_logger", fake)
    real_stage = audit_outbox.stage

    def _stage(db, **kw):
        seen.append(kw)
        return real_stage(db, **kw)

    monkeypatch.setattr(audit_outbox, "stage", _stage)
    return seen


@pytest.fixture
def object_lock(monkeypatch) -> list[tuple[str, bool]]:
    """Every ``set_object_legal_hold(path, on)`` the removal makes."""
    calls: list[tuple[str, bool]] = []

    def _record(path: str, on: bool) -> bool:
        calls.append((path, on))
        return True

    monkeypatch.setattr("app.services.storage.object_controls.set_object_legal_hold", _record)
    return calls


def _links(db, file_uuid) -> list[TakedownNoticeFile]:
    db.expire_all()
    return list(
        db.query(TakedownNoticeFile)
        .filter(TakedownNoticeFile.file_uuid == file_uuid)
        .order_by(TakedownNoticeFile.id)
    )


def _events(audit, outcome: AuditOutcome | None = None) -> list[dict]:
    return [
        kw
        for kw in audit
        if kw["event_type"] == AuditEventType.ADMIN_FILE_REMOVE
        and (outcome is None or kw["outcome"] == outcome)
    ]


def _second_notice(db, admin):
    """A second complainant's notice, recorded and committed."""
    from app.core.enums import TakedownNoticeType
    from app.services.takedown.takedown_notice_service import create_notice

    notice = create_notice(
        db,
        handler=admin,
        authority="platform",
        notice_type=TakedownNoticeType.DMCA,
        received_at=datetime.now(UTC),
        requester_reference="CASE-2",
        basis="second letter",
    )
    db.commit()
    return notice


def _upheld(db, owner, admin, *, actor=None, legal_hold=True, **file_extra) -> MediaFile:
    """A recording under a takedown whose link is upheld; the takedown placed its own hold."""
    file: MediaFile = _file(db, owner, **file_extra)
    path = file.storage_path
    file.storage_path = ""  # quarantining must not reach a bucket
    db.commit()
    quarantine_file(
        db,
        file,
        actor=actor or TakedownActor.platform(admin),
        reason="DMCA-1",
        operator_action_reason="operator decided",
        legal_hold=legal_hold,
    )
    (link,) = _links(db, file.uuid)
    transition_link(db, link, to=UPHELD, received_at=None, note="upheld by counsel")
    file.storage_path = path
    db.commit()
    return file


def _exists(db, file_uuid) -> bool:
    db.expire_all()
    return db.query(MediaFile.id).filter(MediaFile.uuid == file_uuid).first() is not None


def _remove(client, headers, file_uuid, **body):
    return client.post(f"/api/admin/files/{file_uuid}/remove", headers=headers, json=body)


def _detail(response) -> dict:
    detail: dict = response.json()["detail"]
    return detail


# --- the happy path -----------------------------------------------------------------------


def test_an_upheld_takedown_is_removed_with_its_chat_content_and_every_trace_is_recorded(
    client, admin_token_headers, admin_user, normal_user, db_session, audit, object_lock
):
    file = _upheld(db_session, normal_user, admin_user)
    file_uuid, path = file.uuid, file.storage_path
    (before,) = _links(db_session, file_uuid)
    decided_at, decision = before.outcome_at, before.outcome_note
    scope = {"file_uuids": [str(file_uuid)]}
    conversation_uuid, message_id = _answer(db_session, normal_user, file, cited=True, scope=scope)

    response = _remove(client, admin_token_headers, file_uuid, reason="counsel confirmed")

    assert response.status_code == status.HTTP_200_OK, response.text
    body = response.json()
    assert body["uuid"] == str(file_uuid)
    assert body["removed"] is True
    assert body["complete"] is True
    assert body["chat_messages_withdrawn"] == 1
    assert not _exists(db_session, file_uuid)
    # The answer goes with the file (the legal tier), and the scope that named it is refused.
    row = _row(db_session, message_id)
    assert (row.content, row.reasoning_content, row.source_state) == ("", None, "withdrawn")
    assert ANSWER not in response.text
    scope_json, withdrawn_at = scope_of(
        db_session, "chat_conversation", _conversation_id(db_session, conversation_uuid)
    )
    assert scope_json["file_uuids"] == [] and withdrawn_at is not None
    # The record says what became of the file, and survives it.
    (link,) = _links(db_session, file_uuid)
    assert (link.status, link.file_id) == ("removed", None)
    # The upheld decision and counsel's note are kept; the removal has its own timestamp.
    assert decision == "upheld by counsel"
    assert (link.outcome_at, link.outcome_note) == (decided_at, decision)
    assert link.removed_at is not None
    assert body["link_uuids"] == [str(link.uuid)]
    # The takedown's own object lock is lifted before the object is destroyed.
    assert object_lock == [(path, False)]
    # And one audit event, by the operator, about the file's owner.
    (event,) = _events(audit)
    assert event["outcome"] == AuditOutcome.SUCCESS
    assert event["user_id"] == admin_user.id and event["target_user_id"] == normal_user.id
    assert event["details"]["file_uuid"] == str(file_uuid)
    assert event["details"]["link_uuids"] == [str(link.uuid)]
    assert event["details"]["chat_messages_withdrawn"] == 1
    assert event["details"]["cleared_legal_hold"] is True
    assert event["details"]["reason"] == "counsel confirmed"
    # The record was staged in the destroy's own transaction.
    staged = db_session.query(AuditOutbox).filter(AuditOutbox.event_type == "admin.file.remove")
    assert staged.count() == 1


def _conversation_id(db, conversation_uuid: str) -> int:
    from app.models.chat import ChatConversation

    return int(
        db.query(ChatConversation.id).filter(ChatConversation.uuid == conversation_uuid).scalar()
    )


def test_a_second_complainant_link_is_closed_with_the_first(
    client, admin_token_headers, admin_user, normal_user, db_session, audit, object_lock
):
    file = _upheld(db_session, normal_user, admin_user)
    file_uuid = file.uuid
    quarantine_file(
        db_session,
        file,
        actor=TakedownActor.platform(admin_user),
        reason="second",
        notice=_second_notice(db_session, admin_user),
        legal_hold=True,
    )

    response = _remove(client, admin_token_headers, file_uuid)

    assert response.status_code == status.HTTP_200_OK, response.text
    links = _links(db_session, file_uuid)
    assert sorted(lk.status for lk in links) == ["removed", "removed"]
    # The undecided link gets an outcome time (its CHECK needs one), the removal time on both.
    assert all(lk.outcome_at is not None and lk.removed_at is not None for lk in links)


# --- what it refuses ---------------------------------------------------------------------


def test_an_open_takedown_is_refused_and_nothing_changes(
    client, admin_token_headers, admin_user, normal_user, db_session, audit, object_lock
):
    file = _file(db_session, normal_user)
    file.storage_path = ""
    db_session.commit()
    quarantine_file(
        db_session,
        file,
        actor=TakedownActor.platform(admin_user),
        reason="DMCA-1",
        operator_action_reason="operator decided",
    )
    file_uuid = file.uuid
    _, message_id = _answer(db_session, normal_user, file, cited=True)

    response = _remove(client, admin_token_headers, file_uuid)

    assert response.status_code == status.HTTP_409_CONFLICT
    assert _detail(response)["code"] == "takedown_removal_not_upheld"
    assert _exists(db_session, file_uuid)
    db_session.refresh(file)
    assert file.legal_hold is True and file.is_quarantined is True
    assert _row(db_session, message_id).content == ANSWER
    assert [lk.status for lk in _links(db_session, file_uuid)] == ["open"]
    assert object_lock == []
    (event,) = _events(audit, AuditOutcome.FAILURE)
    assert event["error_code"] == "takedown_removal_not_upheld"


def test_a_file_that_was_never_taken_down_is_refused(
    client, admin_token_headers, normal_user, db_session, audit
):
    file = _file(db_session, normal_user)

    response = _remove(client, admin_token_headers, file.uuid)

    assert response.status_code == status.HTTP_409_CONFLICT
    assert _detail(response)["code"] == "takedown_removal_not_upheld"
    assert _exists(db_session, file.uuid)


def test_a_released_takedown_cannot_be_removed(
    client, admin_token_headers, admin_user, normal_user, db_session, audit, object_lock
):
    file = _upheld(db_session, normal_user, admin_user)
    release_file(db_session, file, actor=TakedownActor.platform(admin_user))

    response = _remove(client, admin_token_headers, file.uuid)

    assert response.status_code == status.HTTP_409_CONFLICT
    assert _exists(db_session, file.uuid)


@pytest.mark.parametrize("authority", [AUTHORITY_ORGANIZATION, AUTHORITY_PLATFORM])
def test_another_hold_refuses_the_removal_and_the_takedowns_own_hold_stays_on(
    client, admin_token_headers, admin_user, normal_user, db_session, audit, object_lock, authority
):
    org = Organization(name="Hold Org", slug=f"org-{uuid_pkg.uuid4().hex[:8]}")
    db_session.add(org)
    db_session.commit()
    file = _upheld(db_session, normal_user, admin_user, organization_id=org.id)
    _, message_id = _answer(db_session, normal_user, file, cited=True)
    holds.place_file_hold(
        db_session,
        org_id=org.id if authority == AUTHORITY_ORGANIZATION else None,
        actor=admin_user,
        files=[file],
        reason="litigation",
        authority=authority,
    )
    db_session.commit()
    file_uuid = file.uuid

    response = _remove(client, admin_token_headers, file_uuid)

    assert response.status_code == status.HTTP_409_CONFLICT
    detail = _detail(response)
    assert detail["error"] == "FILE_UNDER_LEGAL_HOLD"
    assert detail["held_by"] == [authority]
    assert "litigation" not in response.text  # a hold's reason is never in a refusal
    assert _exists(db_session, file_uuid)
    db_session.refresh(file)
    assert file.legal_hold is True
    assert _row(db_session, message_id).content == ANSWER
    assert [lk.status for lk in _links(db_session, file_uuid)] == ["upheld"]
    assert object_lock == []
    (event,) = _events(audit, AuditOutcome.FAILURE)
    assert event["error_code"] == "FILE_UNDER_LEGAL_HOLD"


def test_a_destroy_that_fails_puts_the_takedowns_hold_back(
    client,
    admin_token_headers,
    admin_user,
    normal_user,
    db_session,
    audit,
    object_lock,
    monkeypatch,
):
    file = _upheld(db_session, normal_user, admin_user)
    path = file.storage_path
    _, message_id = _answer(db_session, normal_user, file, cited=True)
    monkeypatch.setattr(
        takedown_removal,
        "purge_media_file",
        lambda db, f, **kw: {"deleted": False, "error": "Delete failed (OSError)"},
    )

    response = _remove(client, admin_token_headers, file.uuid)

    assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
    assert _detail(response)["code"] == "takedown_removal_failed"
    assert "OSError" not in response.text
    assert _exists(db_session, file.uuid)
    db_session.refresh(file)
    assert file.legal_hold is True and file.is_quarantined is True
    assert [lk.status for lk in _links(db_session, file.uuid)] == ["upheld"]
    assert _row(db_session, message_id).content == ANSWER
    # Lifted for the destroy, then back on: the hold is never left off a file that survived.
    assert object_lock == [(path, False), (path, True)]
    (event,) = _events(audit, AuditOutcome.FAILURE)
    assert event["error_code"] == "takedown_removal_failed"


def test_a_copy_that_could_not_be_destroyed_is_reported_not_hidden(
    client,
    admin_token_headers,
    admin_user,
    normal_user,
    db_session,
    audit,
    object_lock,
    monkeypatch,
):
    file = _upheld(db_session, normal_user, admin_user)
    monkeypatch.setattr(
        fcs, "_purge_external_copies", lambda plan: [{"store": "object_storage", "error": "x"}]
    )

    response = _remove(client, admin_token_headers, file.uuid)

    assert response.status_code == status.HTTP_200_OK, response.text
    assert response.json()["complete"] is False
    assert response.json()["residual_errors"] == 1
    assert not _exists(db_session, file.uuid)
    (event,) = _events(audit)
    assert event["outcome"] == AuditOutcome.PARTIAL


# --- what changes while the copies are being destroyed (F1, F4) -----------------------------


def _during_the_copy_destroy(monkeypatch, action) -> None:
    """Run ``action()`` where another administrator could: after the row lock is released and
    before the row delete rechecks (the stores are destroyed with no transaction open)."""

    def _copies(plan):
        action()
        return []

    monkeypatch.setattr(fcs, "_purge_external_copies", _copies)


def test_a_release_that_lands_while_the_copies_are_destroyed_stops_the_row_delete(
    client,
    admin_token_headers,
    admin_user,
    normal_user,
    db_session,
    audit,
    object_lock,
    monkeypatch,
):
    file = _upheld(db_session, normal_user, admin_user)
    path = file.storage_path
    _, message_id = _answer(db_session, normal_user, file, cited=True)
    _during_the_copy_destroy(
        monkeypatch,
        lambda: release_file(db_session, file, actor=TakedownActor.platform(admin_user)),
    )

    response = _remove(client, admin_token_headers, file.uuid)

    assert response.status_code == status.HTTP_200_OK, response.text
    body = response.json()
    assert (body["removed"], body["complete"], body["stopped_because"]) == (
        False,
        False,
        "takedown_changed",
    )
    # The file survives, released: a released file is never destroyed under the legal tier.
    assert _exists(db_session, file.uuid)
    db_session.refresh(file)
    assert (file.is_quarantined, file.legal_hold) == (False, False)
    assert _row(db_session, message_id).content == ANSWER
    # The release's record is not rewritten as a removal, and the hold is not put back.
    assert [lk.status for lk in _links(db_session, file.uuid)] == ["released"]
    assert (path, True) not in object_lock
    (event,) = _events(audit)
    assert event["outcome"] == AuditOutcome.PARTIAL
    assert event["error_code"] == "takedown_removal_stopped_after_destroy"


def test_a_hold_that_lands_while_the_copies_are_destroyed_is_reported_and_the_takedown_stays(
    client,
    admin_token_headers,
    admin_user,
    normal_user,
    db_session,
    audit,
    object_lock,
    monkeypatch,
):
    org = Organization(name="Late Hold Org", slug=f"org-{uuid_pkg.uuid4().hex[:8]}")
    db_session.add(org)
    db_session.commit()
    file = _upheld(db_session, normal_user, admin_user, organization_id=org.id)
    path = file.storage_path

    def _hold_lands():
        holds.place_file_hold(
            db_session, org_id=org.id, actor=admin_user, files=[file], reason="late matter"
        )
        db_session.commit()

    _during_the_copy_destroy(monkeypatch, _hold_lands)

    response = _remove(client, admin_token_headers, file.uuid)

    body = response.json()
    assert response.status_code == status.HTTP_200_OK, response.text
    assert (body["removed"], body["stopped_because"]) == (False, "legal_hold")
    assert "late matter" not in response.text
    assert _exists(db_session, file.uuid)
    db_session.refresh(file)
    assert (file.is_quarantined, file.legal_hold) == (True, True), "the takedown's hold is back"
    assert [lk.status for lk in _links(db_session, file.uuid)] == ["upheld"]
    assert object_lock == [(path, False), (path, True)]
    (event,) = _events(audit)
    assert event["outcome"] == AuditOutcome.PARTIAL


def test_a_notice_recorded_while_the_copies_are_destroyed_is_closed_with_the_removal(
    client,
    admin_token_headers,
    admin_user,
    normal_user,
    db_session,
    audit,
    object_lock,
    monkeypatch,
):
    file = _upheld(db_session, normal_user, admin_user)
    file_uuid = file.uuid
    second = _second_notice(db_session, admin_user)

    def _second_complainant():
        file.storage_path = ""  # quarantining must not reach a bucket
        db_session.commit()
        quarantine_file(
            db_session,
            file,
            actor=TakedownActor.platform(admin_user),
            reason="second",
            notice=second,
            legal_hold=False,
        )

    _during_the_copy_destroy(monkeypatch, _second_complainant)

    response = _remove(client, admin_token_headers, file_uuid)

    assert response.status_code == status.HTTP_200_OK, response.text
    assert response.json()["removed"] is True
    assert not _exists(db_session, file_uuid)
    links = _links(db_session, file_uuid)
    assert sorted(lk.status for lk in links) == ["removed", "removed"], "no link is left open"
    assert {str(lk.uuid) for lk in links} == set(response.json()["link_uuids"])


# --- the record and the destroy are one transaction (F2) ----------------------------------


def test_a_record_that_cannot_be_written_keeps_the_file_and_says_the_copies_are_gone(
    client,
    admin_token_headers,
    admin_user,
    normal_user,
    db_session,
    audit,
    object_lock,
    monkeypatch,
):
    """The row delete is rolled back with its record, but the stores were destroyed by then (the
    purge's phase 2): the answer and the audit event say so, they do not claim nothing happened."""
    file = _upheld(db_session, normal_user, admin_user)
    path = file.storage_path
    _, message_id = _answer(db_session, normal_user, file, cited=True)

    def _refuse(db, **kw):
        raise RuntimeError("the outbox is down")

    monkeypatch.setattr(audit_outbox, "stage", _refuse)

    response = _remove(client, admin_token_headers, file.uuid)

    assert response.status_code == status.HTTP_200_OK, response.text
    body = response.json()
    assert (body["removed"], body["complete"], body["stopped_because"]) == (False, False, "error")
    assert "outbox" not in response.text
    # Nothing in the database was half done: the row, its answers and its links are as they
    # were, and the takedown's hold is back.
    assert _exists(db_session, file.uuid)
    db_session.refresh(file)
    assert (file.is_quarantined, file.legal_hold) == (True, True)
    assert [lk.status for lk in _links(db_session, file.uuid)] == ["upheld"]
    assert _row(db_session, message_id).content == ANSWER
    assert object_lock == [(path, False), (path, True)]
    (event,) = _events(audit)
    assert event["outcome"] == AuditOutcome.PARTIAL
    assert event["error_code"] == "takedown_removal_stopped_after_destroy"
    assert event["details"]["stopped_because"] == "error"
    assert "refused" not in event["details"]


def test_a_destroy_that_fails_before_any_store_is_touched_is_a_500(
    client,
    admin_token_headers,
    admin_user,
    normal_user,
    db_session,
    audit,
    object_lock,
    monkeypatch,
):
    file = _upheld(db_session, normal_user, admin_user)
    monkeypatch.setattr(
        fcs, "_load_purge_plan", lambda db, f: (_ for _ in ()).throw(RuntimeError("no plan"))
    )

    response = _remove(client, admin_token_headers, file.uuid)

    assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
    assert _detail(response)["code"] == "takedown_removal_failed"
    db_session.refresh(file)
    assert (file.is_quarantined, file.legal_hold) == (True, True)
    (event,) = _events(audit)
    assert event["outcome"] == AuditOutcome.FAILURE


def test_a_file_another_path_destroyed_first_is_a_404_and_its_record_is_left_as_it_was(
    client, admin_token_headers, admin_user, normal_user, db_session, audit, object_lock
):
    """Nothing is left to remove, and a removal must not claim a destroy it did not make: the
    path that did destroy the file (an erasure, a purge) has its own record, and the takedown's
    link stays ``upheld`` with its file gone, which the notice screen shows as a deleted file."""
    file = _upheld(db_session, normal_user, admin_user)
    file_uuid = file.uuid
    release_file(db_session, file, actor=TakedownActor.platform(admin_user))
    quarantine_file(
        db_session,
        file,
        actor=TakedownActor.platform(admin_user),
        reason="again",
        notice=_second_notice(db_session, admin_user),
        legal_hold=False,
    )
    (_, second_link) = _links(db_session, file_uuid)
    transition_link(db_session, second_link, to=UPHELD, received_at=None, note="upheld")
    db_session.commit()
    assert fcs.purge_media_file(db_session, file)["deleted"] is True

    response = _remove(client, admin_token_headers, file_uuid)

    assert response.status_code == status.HTTP_404_NOT_FOUND
    statuses = [(lk.status, lk.file_id) for lk in _links(db_session, file_uuid)]
    assert statuses == [("released", None), ("upheld", None)]
    assert _events(audit, AuditOutcome.SUCCESS) == []


# --- which hold is the takedown's own (F3) ------------------------------------------------


def test_a_hold_deliberately_kept_after_a_release_is_not_lifted_by_a_later_takedown(
    client, admin_token_headers, admin_user, normal_user, db_session, audit, object_lock
):
    """release(clear_legal_hold=False) keeps the operator's hold on purpose (#825); a later
    takedown that placed no hold of its own must not take it away."""
    file = _upheld(db_session, normal_user, admin_user)
    file_uuid = file.uuid
    release_file(db_session, file, actor=TakedownActor.platform(admin_user), clear_legal_hold=False)
    quarantine_file(
        db_session,
        file,
        actor=TakedownActor.platform(admin_user),
        reason="again",
        notice=_second_notice(db_session, admin_user),
        legal_hold=False,
    )
    (_, link) = _links(db_session, file_uuid)
    transition_link(db_session, link, to=UPHELD, received_at=None, note="upheld")
    db_session.commit()

    response = _remove(client, admin_token_headers, file_uuid)

    assert response.status_code == status.HTTP_409_CONFLICT
    assert _detail(response)["error"] == "FILE_UNDER_LEGAL_HOLD"
    assert _detail(response)["held_by"] == ["platform"]
    assert _exists(db_session, file_uuid)
    db_session.refresh(file)
    assert file.legal_hold is True
    assert [lk.status for lk in _links(db_session, file_uuid)][-1] == "upheld"
    assert object_lock == [], "no lock is lifted for a refused removal"


def test_an_organization_never_counts_the_platform_flag_as_its_own_hold(
    admin_user, normal_user, db_session, audit, object_lock
):
    org = Organization(name="Flag Org", slug=f"org-{uuid_pkg.uuid4().hex[:8]}")
    db_session.add(org)
    db_session.commit()
    actor = TakedownActor.organization(admin_user, org.id)
    file = _upheld(
        db_session, normal_user, admin_user, actor=actor, legal_hold=False, organization_id=org.id
    )
    file.legal_hold = True  # the operator's own flag, set after the organization's takedown
    db_session.commit()

    with pytest.raises(takedown_removal.HoldRefusedError) as refused:
        takedown_removal.remove_file(db_session, file, actor=actor)

    assert refused.value.merged().held_by == ["platform"]
    assert _exists(db_session, file.uuid)


# --- a retry, a keep-hold release and a late residual (N2, N3, N4) -----------------------


def test_a_retry_after_a_crash_still_restores_the_hold_the_first_attempt_lifted(
    client,
    admin_token_headers,
    admin_user,
    normal_user,
    db_session,
    audit,
    object_lock,
    monkeypatch,
):
    """A process death after the purge's first commit leaves the flag off on an upheld takedown
    that placed a hold. A retry that then fails must put the hold back, not leave it off."""
    file = _upheld(db_session, normal_user, admin_user)
    path = file.storage_path
    file.legal_hold = False  # what the dead attempt left behind
    db_session.commit()
    monkeypatch.setattr(
        takedown_removal,
        "purge_media_file",
        lambda db, f, **kw: {"deleted": False, "error": "Delete failed (OSError)"},
    )

    response = _remove(client, admin_token_headers, file.uuid)

    assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
    db_session.refresh(file)
    assert (file.is_quarantined, file.legal_hold) == (True, True)
    assert object_lock == [(path, True)], "no lift to repeat, and the lock is put back"
    (event,) = _events(audit)
    assert event["details"]["cleared_legal_hold"] is False
    assert event["details"]["takedown_hold"] is True


def test_a_release_that_keeps_the_hold_and_lands_mid_removal_keeps_it(
    client,
    admin_token_headers,
    admin_user,
    normal_user,
    db_session,
    audit,
    object_lock,
    monkeypatch,
):
    file = _upheld(db_session, normal_user, admin_user)
    _, message_id = _answer(db_session, normal_user, file, cited=True)
    _during_the_copy_destroy(
        monkeypatch,
        lambda: release_file(
            db_session, file, actor=TakedownActor.platform(admin_user), clear_legal_hold=False
        ),
    )

    response = _remove(client, admin_token_headers, file.uuid)

    assert response.status_code == status.HTTP_200_OK, response.text
    assert response.json()["removed"] is False
    db_session.refresh(file)
    assert (file.is_quarantined, file.legal_hold) == (False, True), "the operator's keep-hold holds"
    assert [lk.status for lk in _links(db_session, file.uuid)] == ["released"]
    assert _row(db_session, message_id).content == ANSWER


def test_a_copy_that_only_the_post_commit_refresh_could_not_fix_makes_the_removal_incomplete(
    client,
    admin_token_headers,
    admin_user,
    normal_user,
    db_session,
    audit,
    object_lock,
    monkeypatch,
):
    file = _upheld(db_session, normal_user, admin_user)
    monkeypatch.setattr(
        fcs,
        "_refresh_surviving_centroids",
        lambda db, owner_id, plan: [{"store": "speaker_centroids", "error": "x"}],
    )

    response = _remove(client, admin_token_headers, file.uuid)

    assert response.status_code == status.HTTP_200_OK, response.text
    body = response.json()
    assert (body["removed"], body["complete"], body["residual_errors"]) == (True, False, 1)
    assert not _exists(db_session, file.uuid)
    outcomes = [e["outcome"] for e in _events(audit)]
    assert outcomes == [AuditOutcome.SUCCESS, AuditOutcome.PARTIAL], (
        "the staged record is final once committed; the late residual is a second, partial event"
    )


# --- who may ask -------------------------------------------------------------------------


def test_a_non_admin_is_refused_like_the_sibling_takedown_routes(
    client, user_token_headers, admin_user, normal_user, db_session
):
    file = _upheld(db_session, normal_user, admin_user)

    response = _remove(client, user_token_headers, file.uuid)

    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert _exists(db_session, file.uuid)


def test_a_missing_file_is_a_404(client, admin_token_headers):
    response = _remove(client, admin_token_headers, uuid_pkg.uuid4())

    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_an_organization_removes_only_its_own_takedown(
    admin_user, normal_user, db_session, audit, object_lock
):
    org = Organization(name="Own Org", slug=f"org-{uuid_pkg.uuid4().hex[:8]}")
    other = Organization(name="Other Org", slug=f"org-{uuid_pkg.uuid4().hex[:8]}")
    db_session.add_all([org, other])
    db_session.commit()
    org_actor = TakedownActor.organization(admin_user, org.id)
    own = _upheld(
        db_session,
        normal_user,
        admin_user,
        actor=org_actor,
        legal_hold=False,
        organization_id=org.id,
    )
    platform_held = _upheld(db_session, normal_user, admin_user, organization_id=org.id)
    foreign = _upheld(
        db_session,
        normal_user,
        admin_user,
        actor=TakedownActor.organization(admin_user, other.id),
        legal_hold=False,
        organization_id=other.id,
    )
    own_uuid = own.uuid

    with pytest.raises(TakedownRefusedError) as outranked:
        takedown_removal.remove_file(db_session, platform_held, actor=org_actor)
    with pytest.raises(TakedownRefusedError) as hidden:
        takedown_removal.remove_file(db_session, foreign, actor=org_actor)
    result = takedown_removal.remove_file(db_session, own, actor=org_actor)

    assert (outranked.value.status_code, outranked.value.code) == (403, "takedown_platform_origin")
    assert (hidden.value.status_code, hidden.value.code) == (404, "takedown_file_not_found")
    assert result.file_uuid == str(own_uuid)
    assert not _exists(db_session, own_uuid)
    assert _exists(db_session, platform_held.uuid) and _exists(db_session, foreign.uuid)
    assert [e["outcome"] for e in _events(audit)] == [
        AuditOutcome.FAILURE,
        AuditOutcome.FAILURE,
        AuditOutcome.SUCCESS,
    ]
    assert object_lock == []  # an organization takedown places no object lock


def test_the_service_refuses_a_file_that_is_not_upheld_with_a_notice_error(
    admin_user, normal_user, db_session, audit
):
    file = _file(db_session, normal_user)

    with pytest.raises(TakedownNoticeError) as refused:
        takedown_removal.remove_file(db_session, file, actor=TakedownActor.platform(admin_user))

    assert (refused.value.status_code, refused.value.code) == (409, "takedown_removal_not_upheld")


# --- the negative control: an ordinary delete still keeps the chat ------------------------


def test_a_plain_purge_of_a_released_recording_still_keeps_the_chat_answer(
    client, user_token_headers, admin_user, normal_user, db_session, audit
):
    """The removal is the only takedown path that takes the chat; releasing and purging does not."""
    file = _upheld(db_session, normal_user, admin_user)
    conversation_uuid, message_id = _answer(db_session, normal_user, file, cited=True)
    release_file(db_session, file, actor=TakedownActor.platform(admin_user))

    result = fcs.purge_media_file(db_session, file)

    assert result["deleted"] is True, result
    assert result["chat_messages_marked"] == 1
    assistant = _assistant(client, user_token_headers, conversation_uuid)
    assert (assistant["content"], assistant["source_state"]) == (ANSWER, "source_deleted")
    assert _row(db_session, message_id).content == ANSWER
