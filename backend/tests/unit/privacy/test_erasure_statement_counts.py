"""The erasure sweeps issue a constant number of statements, however many rows they cover.

``select_subjects`` asked "is this user alive?" once per ledger entry (up to 500 a tick) and the
re-run state counted the member's rows with two statements per table (24); both are set-based now.
Needs Postgres: run with ``scripts/test/run-backend-tests.sh --throwaway-db``.
"""

from __future__ import annotations

from datetime import UTC
from datetime import datetime

import pytest
from app_plan import capture

from app.core.config import settings
from app.services.privacy import erasure_index_reconcile as reconcile
from app.services.privacy import erasure_ledger_service as ledger
from app.services.privacy import erasure_org_member_rerun as rerun
from tests.fixtures.tag_world import make_org
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit


def _completed_entries(db, count: int) -> None:
    for i in range(count):
        # The subject's row is gone, as after an erasure: the entry names ids only.
        entry = ledger.record_request(
            db, subject_type="user", subject_user_id=900_000 + i, subject_user_uuid=None
        )
        assert entry is not None
        entry.status = "complete"
        entry.completed_at = datetime.now(UTC)
    db.commit()


def test_select_subjects_statement_count_does_not_grow_with_the_page(
    db_session, tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    _completed_entries(db_session, 1)
    one = capture(db_session, lambda: reconcile.select_subjects(db_session, limit=1))
    _completed_entries(db_session, 3)
    four = capture(db_session, lambda: reconcile.select_subjects(db_session, limit=4))

    assert len(one) == len(four), (len(one), len(four))


def test_rerun_state_is_one_statement_for_every_table(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    user, org = make_user(db_session, "rerunsc"), make_org(db_session, "rerunsc")
    entry = ledger.record_request(
        db_session,
        subject_type="org_member",
        subject_user_id=user.id,
        subject_user_uuid=user.uuid,
        subject_organization_id=org.id,
        subject_organization_uuid=org.uuid,
    )
    assert entry is not None
    entry.completed_at = datetime.now(UTC)

    statements = capture(db_session, lambda: rerun.rerun_state(db_session, entry))

    assert len(statements) == 1, len(statements)
