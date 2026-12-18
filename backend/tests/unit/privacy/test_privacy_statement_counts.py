"""Privacy services issue the same number of read statements for 1 row as for 4 (BE-9a.2r).

Needs Postgres: run with ``scripts/test/run-backend-tests.sh --throwaway-db``.
"""

from __future__ import annotations

import uuid
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest
from app_plan import capture

from app.models.privacy_export import PrivacyExport
from app.models.speaker import SpeakerProfile
from app.services.privacy import retention_steps
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 18, 5, 0, tzinfo=UTC)


def _ready_exports(db, label: str, count: int) -> None:
    user = make_user(db, label)
    for i in range(count):
        db.add(
            PrivacyExport(
                uuid=uuid.uuid4(),
                user_id=user.id,
                scope="account",
                status="ready",
                object_key=f"exports/{label}/{i}.zip",
                sha256="a" * 64,
                expires_at=NOW - timedelta(hours=1),
                counts={},
            )
        )
    db.commit()


def test_expiring_exports_issues_the_same_statements_for_one_archive_as_for_four(
    db_session, monkeypatch
):
    import app.services.storage.objects as objects_minio_service

    monkeypatch.setattr(objects_minio_service, "delete_file", lambda key: None)
    # The steps close the session they are given; the fixture's must survive the second call.
    monkeypatch.setattr(db_session, "close", lambda: None)

    def factory():
        return db_session

    _ready_exports(db_session, "stmt1", 1)
    one = capture(db_session, lambda: retention_steps.expire_exports(factory, NOW))
    _ready_exports(db_session, "stmt4", 4)
    four = capture(db_session, lambda: retention_steps.expire_exports(factory, NOW))

    assert len(one) == len(four)


def test_loading_the_profiles_of_a_batch_is_one_statement(db_session):
    from app.services.privacy import profile_privacy_queries

    user = make_user(db_session, "stmtp")
    ids = []
    for i in range(4):
        profile = SpeakerProfile(uuid=uuid.uuid4(), user_id=user.id, name=f"p{i}")
        db_session.add(profile)
        db_session.flush()
        ids.append(profile.id)
    db_session.commit()

    one = capture(db_session, lambda: profile_privacy_queries.profiles_by_ids(db_session, ids[:1]))
    four = capture(db_session, lambda: profile_privacy_queries.profiles_by_ids(db_session, ids))

    assert len(one) == len(four) == 1
