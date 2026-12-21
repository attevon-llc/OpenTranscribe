"""The data subject request workflow: transitions, outcomes, deadlines, extension, links (#1132).

The service is driven against an in-memory stand-in for ``dsr_queries.transition`` that enforces
the same contract as the real conditional ``UPDATE`` (it moves a row only while its status is one
of ``from_statuses``), so these cases pin the service's decisions, not the database; the database
half (the real UPDATE, the CHECK constraints) is ``tests/api/test_privacy_requests_api.py``.
"""

from __future__ import annotations

import uuid
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any
from typing import cast

import pytest
from sqlalchemy.orm import Session

from app.core.privacy_defaults import DSR_MAX_EXTENSION_DAYS
from app.core.privacy_defaults import PRIVACY_DSR_LOG_RETENTION_DAYS_KEY
from app.core.privacy_defaults import PRIVACY_DSR_RESPONSE_DAYS_KEY
from app.models.data_subject_request import DSR_STATUSES
from app.models.data_subject_request import DataSubjectRequest
from app.services.privacy import dsr_link_queries
from app.services.privacy import dsr_queries
from app.services.privacy import dsr_service
from app.services.privacy.dsr_service import DsrError

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
#: The stand-in store ignores the session, so none is needed.
DB = cast(Session, None)


def _row(status: str = "received", **over: Any) -> DataSubjectRequest:
    base: dict[str, Any] = {
        "id": 1,
        "uuid": uuid.uuid4(),
        "kind": "export",
        "status": status,
        "channel": "self_service",
        "subject_user_id": 7,
        "subject_user_uuid": uuid.uuid4(),
        "received_at": NOW,
        "due_at": NOW + timedelta(days=30),
        "extended_due_at": None,
        "extension_reason": None,
        "organization_id": None,
    }
    return DataSubjectRequest(**{**base, **over})


@pytest.fixture
def settings_values(monkeypatch) -> dict[str, int]:
    values = {PRIVACY_DSR_RESPONSE_DAYS_KEY: 30, PRIVACY_DSR_LOG_RETENTION_DAYS_KEY: 0}
    monkeypatch.setattr(dsr_service, "int_setting", lambda db, key: values[key])
    return values


@pytest.fixture
def store(monkeypatch, settings_values) -> dict[int, DataSubjectRequest]:
    """Rows by id behind a ``transition`` with the real one's contract."""
    rows: dict[int, DataSubjectRequest] = {}

    def transition(db, request_id, *, from_statuses, values):
        row = rows[request_id]
        if row.status not in list(from_statuses):
            return None
        for key, value in values.items():
            setattr(row, key, value)
        return row

    monkeypatch.setattr(dsr_queries, "transition", transition)
    return rows


def _with(store, row: DataSubjectRequest) -> DataSubjectRequest:
    store[int(row.id)] = row
    return row


ACTIONS = {
    "start": lambda row: dsr_service.start(DB, row, handler_id=2),
    "complete": lambda row: dsr_service.close(
        DB, row, status="completed", outcome="fulfilled", response_note=None, handler_id=2
    ),
    "reject": lambda row: dsr_service.close(
        DB, row, status="rejected", outcome="refused_exemption", response_note="why", handler_id=2
    ),
    "cancel": lambda row: dsr_service.cancel_by_subject(DB, row),
}
#: Which statuses each action may leave: the workflow in one table.
LEGAL = {
    "start": {"received"},
    "complete": {"in_progress"},
    "reject": {"received", "in_progress"},
    "cancel": {"received", "in_progress"},
}


#: Where each action leaves a request it is allowed to move.
RESULT = {
    "start": "in_progress",
    "complete": "completed",
    "reject": "rejected",
    "cancel": "cancelled",
}


@pytest.mark.parametrize("action", sorted(ACTIONS))
@pytest.mark.parametrize("status", DSR_STATUSES)
def test_every_action_moves_exactly_the_statuses_the_workflow_allows(store, action, status):
    row = _with(store, _row(status))
    if status in LEGAL[action]:
        assert ACTIONS[action](row).status == RESULT[action]
    else:
        with pytest.raises(DsrError) as refused:
            ACTIONS[action](row)
        assert (refused.value.code, refused.value.status) == ("not_open", 409)
        assert row.status == status


def test_a_closed_request_never_reopens(store):
    for status in ("completed", "rejected", "cancelled"):
        row = _with(store, _row(status))
        for action in ACTIONS.values():
            with pytest.raises(DsrError):
                action(row)


def test_closing_needs_an_outcome_the_status_accepts_and_a_refusal_needs_its_reason(store):
    row = _with(store, _row("in_progress"))
    with pytest.raises(DsrError) as wrong:
        dsr_service.close(
            DB,
            row,
            status="completed",
            outcome="refused_identity",
            response_note=None,
            handler_id=1,
        )
    assert wrong.value.code == "invalid_outcome"
    with pytest.raises(DsrError) as silent:
        dsr_service.close(
            DB,
            row,
            status="rejected",
            outcome="refused_exemption",
            response_note="  ",
            handler_id=1,
        )
    assert silent.value.code == "note_required"
    with pytest.raises(DsrError) as unknown:
        dsr_service.close(
            DB, row, status="cancelled", outcome="fulfilled", response_note=None, handler_id=1
        )
    assert unknown.value.code == "invalid_status"
    assert row.status == "in_progress"


def test_closing_stamps_the_completion_and_the_outcome(store):
    row = _with(store, _row("in_progress"))
    done = dsr_service.close(
        DB,
        row,
        status="completed",
        outcome="partially_fulfilled",
        response_note=" sent ",
        handler_id=9,
    )
    assert (done.status, done.outcome, done.response_note, done.handled_by_user_id) == (
        "completed",
        "partially_fulfilled",
        "sent",
        9,
    )
    assert done.completed_at is not None
    assert done.retain_until is None


def test_the_log_retention_setting_decides_when_a_closed_row_may_be_deleted(store, settings_values):
    settings_values[PRIVACY_DSR_LOG_RETENTION_DAYS_KEY] = 365
    row = _with(store, _row("received"))
    done = dsr_service.cancel_by_subject(DB, row)
    assert done.outcome == "withdrawn_by_subject"
    assert done.retain_until is not None and done.completed_at is not None
    assert done.retain_until - done.completed_at == timedelta(days=365)


# --- deadlines ----------------------------------------------------------------------------------


def test_the_deadline_is_the_receipt_plus_the_configured_days(store, settings_values, monkeypatch):
    made: list[dict] = []

    def insert(db, **fields):
        made.append(fields)
        return _row()

    monkeypatch.setattr(dsr_queries, "insert_request", insert)
    settings_values[PRIVACY_DSR_RESPONSE_DAYS_KEY] = 45
    received = NOW - timedelta(days=3)
    monkeypatch.setattr(dsr_service, "now", lambda: NOW)

    dsr_service.create(
        DB,
        kind="access",
        channel="admin_recorded",
        organization_id=None,
        subject_reference="a letter from J. Doe",
        received_at=received,
    )

    assert made[0]["due_at"] == received + timedelta(days=45)
    assert made[0]["received_at"] == received


@pytest.mark.parametrize("offset_days", [-400, 1])
def test_a_request_cannot_claim_an_impossible_receipt_time(store, monkeypatch, offset_days):
    monkeypatch.setattr(dsr_service, "now", lambda: NOW)
    with pytest.raises(DsrError) as bad:
        dsr_service.create(
            DB,
            kind="access",
            channel="admin_recorded",
            organization_id=None,
            subject_reference="x",
            received_at=NOW + timedelta(days=offset_days),
        )
    assert (bad.value.code, bad.value.status) == ("received_at_out_of_range", 422)


def test_a_request_names_a_subject_and_a_known_kind(store):
    with pytest.raises(DsrError) as nobody:
        dsr_service.create(DB, kind="access", channel="self_service", organization_id=None)
    assert nobody.value.code == "subject_required"
    with pytest.raises(DsrError) as kind:
        dsr_service.create(
            DB, kind="sell", channel="self_service", organization_id=None, subject_reference="x"
        )
    assert kind.value.code == "invalid_kind"


def test_only_an_open_request_past_its_effective_deadline_is_overdue():
    late = NOW - timedelta(days=1)
    assert dsr_service.is_overdue(_row("received", due_at=late), NOW)
    assert dsr_service.is_overdue(_row("in_progress", due_at=late), NOW)
    assert not dsr_service.is_overdue(_row("completed", due_at=late), NOW)
    extended = _row(
        "received", due_at=late, extended_due_at=NOW + timedelta(days=5), extension_reason="x"
    )
    assert not dsr_service.is_overdue(extended, NOW)
    assert dsr_service.effective_due(extended) == NOW + timedelta(days=5)


# --- extension ----------------------------------------------------------------------------------


def test_an_extension_within_the_cap_is_recorded_with_its_reason(store):
    row = _with(store, _row("in_progress"))
    longest = row.due_at + timedelta(days=DSR_MAX_EXTENSION_DAYS)
    done = dsr_service.extend(DB, row, extended_due_at=longest, reason="  complex request ")
    assert (done.extended_due_at, done.extension_reason) == (longest, "complex request")


@pytest.mark.parametrize(
    ("days", "reason", "code"),
    [
        (DSR_MAX_EXTENSION_DAYS + 1, "why", "extension_too_long"),
        (0, "why", "extension_not_later"),
        (-3, "why", "extension_not_later"),
        (10, "   ", "reason_required"),
    ],
)
def test_an_extension_past_the_cap_or_not_later_or_without_a_reason_is_refused(
    store, days, reason, code
):
    row = _with(store, _row())
    with pytest.raises(DsrError) as refused:
        dsr_service.extend(
            DB, row, extended_due_at=row.due_at + timedelta(days=days), reason=reason
        )
    assert (refused.value.code, refused.value.status) == (code, 422)
    assert row.extended_due_at is None


def test_a_deadline_is_extended_once_and_only_while_open(store):
    row = _with(store, _row())
    dsr_service.extend(DB, row, extended_due_at=row.due_at + timedelta(days=10), reason="a")
    with pytest.raises(DsrError) as twice:
        dsr_service.extend(DB, row, extended_due_at=row.due_at + timedelta(days=20), reason="b")
    assert twice.value.code == "already_extended"
    closed = _with(store, _row("completed", id=2))
    with pytest.raises(DsrError) as late:
        dsr_service.extend(
            DB, closed, extended_due_at=closed.due_at + timedelta(days=5), reason="c"
        )
    assert late.value.code == "not_open"


# --- links --------------------------------------------------------------------------------------


def test_a_link_must_belong_to_the_requests_subject_and_never_says_which_part_was_wrong(
    store, monkeypatch
):
    row = _with(store, _row("in_progress", organization_id=None))
    other_export = uuid.uuid4()
    mine = uuid.uuid4()
    monkeypatch.setattr(
        dsr_link_queries,
        "export_owner",
        lambda db, u: {mine: (5, 7, None), other_export: (6, 99, None)}.get(u),
    )
    monkeypatch.setattr(dsr_link_queries, "ledger_subject", lambda db, u: (3, uuid.uuid4()))
    monkeypatch.setattr(dsr_link_queries, "consent_record_owner", lambda db, u: (4, 99))

    assert dsr_service.link(DB, row, export_uuid=mine).privacy_export_id == 5
    for kwargs in (
        {"export_uuid": other_export},
        {"export_uuid": uuid.uuid4()},  # unknown: the same answer
        {"erasure_ledger_uuid": uuid.uuid4()},  # another subject's ledger entry
        {"consent_record_uuid": uuid.uuid4()},  # another owner's record
    ):
        with pytest.raises(DsrError) as mismatch:
            dsr_service.link(DB, row, **kwargs)
        assert (mismatch.value.code, mismatch.value.status) == ("link_mismatch", 409)


def test_a_request_with_no_account_cannot_link_an_export(store, monkeypatch):
    row = _with(
        store, _row(subject_user_id=None, subject_user_uuid=None, subject_reference="a letter")
    )
    monkeypatch.setattr(dsr_link_queries, "export_owner", lambda db, u: (5, 7, None))
    with pytest.raises(DsrError) as mismatch:
        dsr_service.link(DB, row, export_uuid=uuid.uuid4())
    assert mismatch.value.code == "link_mismatch"


def test_an_organization_request_links_only_that_organizations_exports(store, monkeypatch):
    row = _with(store, _row(organization_id=3))
    monkeypatch.setattr(dsr_link_queries, "export_owner", lambda db, u: (5, 7, 4))
    with pytest.raises(DsrError):
        dsr_service.link(DB, row, export_uuid=uuid.uuid4())


def test_a_patch_extends_then_links_then_moves_and_reports_what_changed(store, monkeypatch):
    row = _with(store, _row("received"))
    monkeypatch.setattr(dsr_link_queries, "export_owner", lambda db, u: (5, 7, None))
    result, changes = dsr_service.apply_update(
        DB,
        row,
        handler_id=2,
        status="in_progress",
        extended_due_at=row.due_at + timedelta(days=5),
        extension_reason="r",
        export_uuid=uuid.uuid4(),
    )
    assert changes == ["extension", "links", "status"]
    assert result.status == "in_progress"


def test_an_export_is_refused_before_it_exists_when_its_link_would_be_refused():
    own = _row("in_progress", subject_user_id=7, organization_id=3)
    dsr_service.assert_exportable_for(DB, own, owner_id=7, organization_id=3)
    dsr_service.assert_exportable_for(DB, own, owner_id=7, organization_id=None)

    for refused, kwargs in (
        (own, {"owner_id": 8, "organization_id": 3}),
        (own, {"owner_id": 7, "organization_id": 4}),
        (_row("completed"), {"owner_id": 7, "organization_id": None}),
        (
            _row(subject_user_id=None, subject_user_uuid=None),
            {"owner_id": 7, "organization_id": None},
        ),
    ):
        with pytest.raises(DsrError):
            dsr_service.assert_exportable_for(DB, refused, **kwargs)


def test_a_patch_that_would_fail_its_last_step_writes_nothing_first(store):
    """Extension then a refused move: the check runs before any write, so the row is untouched."""
    row = _with(store, _row("received"))
    with pytest.raises(DsrError) as refused:
        dsr_service.apply_update(
            DB,
            row,
            handler_id=1,
            status="completed",
            outcome="fulfilled",
            extended_due_at=row.due_at + timedelta(days=5),
            extension_reason="r",
        )
    assert refused.value.code == "not_open"
    assert row.extended_due_at is None and row.status == "received"


@pytest.mark.parametrize(
    ("attach", "link_field"),
    [
        (
            lambda row: dsr_service.attach_export(DB, row, cast(Any, _Linked(5))),
            "privacy_export_id",
        ),
        (lambda row: dsr_service.attach_erasure(DB, row, 5), "erasure_ledger_id"),
    ],
)
def test_linking_mirrors_the_transition_without_leaving_the_request_dirty(
    store, attach, link_field: str
):
    """The link's conditional UPDATE is the one write (D-007).

    Linking used to assign ``status`` and the link column on the loaded request after the
    conditional ``UPDATE`` had written them, so the next flush wrote both again outside the
    ``received`` check. ``transition_loaded`` mirrors them as committed state instead.
    """
    from sqlalchemy import inspect

    row = _with(store, _row())
    attach(row)

    assert (row.status, getattr(row, link_field)) == ("in_progress", 5)
    state = inspect(row).attrs
    assert not state.status.history.has_changes()
    assert not getattr(state, link_field).history.has_changes()


def test_linking_leaves_a_request_that_is_no_longer_received_alone(store):
    row = _with(store, _row("in_progress"))
    dsr_service.attach_erasure(DB, row, 5)
    assert (row.status, row.erasure_ledger_id) == ("in_progress", None)


class _Linked:
    def __init__(self, id_: int) -> None:
        self.id = id_
