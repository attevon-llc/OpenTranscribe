"""The status refresh and the re-verify issue the same number of statements for 1 row as for many.

``refresh_cleared_speakers`` loaded and updated its speakers in chunks of 500 (501 speakers run it twice), and
``purge_pending.reverify`` opened a session and ran a delete or an update for every row it
re-verified, so statements grew with the data. Both are set-based now (``id = ANY(array)``, one
UPDATE or DELETE for the batch). Needs Postgres: run with
``scripts/test/run-backend-tests.sh --throwaway-db``.
"""

from __future__ import annotations

import pytest
from app_plan import capture
from sqlalchemy.orm import sessionmaker

from app.models.privacy_purge_pending import PrivacyPurgePending
from app.services.privacy import purge
from app.services.privacy import purge_pending
from tests.fixtures.speaker_cleanup_seams import make_file
from tests.fixtures.speaker_cleanup_seams import make_speaker
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit


def test_refresh_statement_count_does_not_grow_with_the_speakers(db_session):
    user = make_user(db_session, "pqrefresh")
    media = make_file(db_session, user)
    speakers = [
        make_speaker(db_session, user, media, name=f"SPEAKER_{i:02d}").id for i in range(501)
    ]
    db_session.commit()

    def run(ids):
        return capture(
            db_session,
            lambda: purge.refresh_cleared_speakers(db_session, ids, reindex=lambda files: 0),
        )

    assert len(run(speakers[:1])) == len(run(speakers)), "statements grew with the speakers"


def test_reverify_statement_count_does_not_grow_with_the_rows(db_session, monkeypatch):
    monkeypatch.setattr(
        "app.services.privacy.gdpr_voiceprint_erasure.delete_speaker_docs_by_ids",
        lambda ids, **_: 0,
    )
    monkeypatch.setattr(
        "app.services.privacy.gdpr_voiceprint_erasure.count_speaker_docs_by_ids",
        lambda ids, **_: 0,
    )
    monkeypatch.setattr("app.services.privacy.purge_report.audit_purge", lambda **_: None)
    factory = sessionmaker(bind=db_session.connection(), join_transaction_mode="create_savepoint")

    def run(rows: int):
        for i in range(rows):
            db_session.add(
                PrivacyPurgePending(
                    task_id=f"pqrev-{rows}-{i}",
                    scope={"kind": "instance_all"},
                    cluster_uuids=[],
                )
            )
        db_session.commit()
        return capture(db_session, lambda: purge_pending.reverify(factory, grace_seconds=-1))

    one = run(1)
    # The first run settled its row; four more rows must not add a statement per row.
    four = run(4)
    assert len(one) == len(four), (len(one), len(four))
