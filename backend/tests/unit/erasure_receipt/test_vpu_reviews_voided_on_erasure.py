"""A voiceprint purge or erasure closes the subject's open upgrade reviews.

An open ``low_quality`` review can trigger a re-embed. Once the subject's voiceprints are purged
or erased, that review must be closed (``gone``) in the same change, so no re-embed can re-create
the voice. Covered: the privacy purge (voiceprints off, consent opt-out) and the GDPR erasures
of an account, of one member of an organization and of an organization (the held-file case: the
speaker rows survive the erasure, so nothing else closes the review).
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest
from sqlalchemy import text

from app.services.privacy.purge_scope import PurgeScope
from app.services.privacy.purge_voiceprints import purge_voiceprints_postgres
from app.services.voiceprint_upgrade import repository as repo
from app.services.voiceprint_upgrade.repository.reviews import NewReview
from app.services.voiceprint_upgrade.vocab import ReviewReason

pytestmark = pytest.mark.unit


def _speaker_with_open_review(db, user_id: int, *, held: bool = False, org_id=None) -> int:
    file_id = db.execute(
        text(
            "INSERT INTO media_file (user_id, organization_id, filename, storage_path, file_size, "
            "content_type, status, legal_hold) VALUES (:u, :o, 'f.wav', 'rv/' || gen_random_uuid(), "
            "1, 'audio/wav', 'completed', :h) RETURNING id"
        ),
        {"u": user_id, "o": org_id, "h": held},
    ).scalar_one()
    speaker_id = db.execute(
        text(
            "INSERT INTO speaker (user_id, media_file_id, name) VALUES (:u, :f, 'S') RETURNING id"
        ),
        {"u": user_id, "f": file_id},
    ).scalar_one()
    created = repo.insert_reviews(
        db,
        [
            NewReview(
                speaker_id=speaker_id,
                media_file_id=file_id,
                owner_user_id=user_id,
                organization_id=org_id,
                reason=ReviewReason.LOW_QUALITY,
                confidence=0.2,
            )
        ],
    )
    assert created == 1
    return int(speaker_id)


def _resolution(db, speaker_id: int) -> tuple[Any, Any]:
    row = db.execute(
        text("SELECT resolved_at, resolution FROM speaker_identity_review WHERE speaker_id = :s"),
        {"s": speaker_id},
    ).one()
    return row[0], row[1]


def test_a_voiceprint_purge_voids_the_open_reviews_of_its_speakers(db_session, normal_user):
    speaker_id = _speaker_with_open_review(db_session, normal_user.id)
    result = purge_voiceprints_postgres(db_session, PurgeScope(kind="user", user_id=normal_user.id))
    resolved_at, resolution = _resolution(db_session, speaker_id)
    assert resolved_at is not None and resolution == "gone"
    assert result.counts["upgrade_reviews_voided"] == 1


def _erase(db, user_id: int):
    from app.services.privacy.gdpr_erasure_service import erase_user

    with (
        patch(
            "app.services.privacy.gdpr_erasure_service._erase_speaker_voiceprints", return_value=0
        ),
        patch("app.services.privacy.gdpr_erasure_service.audit_logger", MagicMock()),
        patch(
            "app.services.privacy.gdpr_erasure_service.receipt_flow.begin",
            return_value=(MagicMock(), {}),
        ),
        patch("app.services.privacy.gdpr_erasure_service.receipt_flow.finish"),
        patch("app.services.privacy.gdpr_erasure_service.erase_extras"),
        patch("app.services.privacy.gdpr_erasure_service.held_voices", MagicMock()),
    ):
        return erase_user(db, user_id)


def test_an_account_erasure_voids_the_reviews_a_legal_hold_keeps(db_session, normal_user):
    speaker_id = _speaker_with_open_review(db_session, normal_user.id, held=True)
    summary = _erase(db_session, normal_user.id)
    assert summary["legal_holds_skipped"] == 1, "control: the held file and its speaker stay"
    resolved_at, resolution = _resolution(db_session, speaker_id)
    assert resolved_at is not None and resolution == "gone"
    assert summary["upgrade_reviews_voided"] == 1


def test_voiding_by_owner_is_scoped(db_session, normal_user, admin_user):
    mine = _speaker_with_open_review(db_session, normal_user.id)
    theirs = _speaker_with_open_review(db_session, admin_user.id)
    assert repo.void_open_reviews_of_owner(db_session, user_id=normal_user.id) == 1
    assert _resolution(db_session, mine)[1] == "gone"
    assert _resolution(db_session, theirs) == (None, None)
    with pytest.raises(ValueError):
        repo.void_open_reviews_of_owner(db_session)


_OPEN_REVIEWS = "pg.speaker_identity_review.open"


@pytest.mark.parametrize("kind", ["user", "org_member", "organization"])
def test_an_open_review_an_erasure_leaves_is_a_residual_of_its_receipt(
    db_session, normal_user, kind
):
    """The receipt counts the subject's open reviews, so one that survives (a failed void, or a
    review the upgrade wrote after it) keeps the erasure unverified: the entry stays deferred
    and the reconciliation sweep runs the erasure, and the void, again."""
    from app.services.erasure_receipt.inventory import stores_for
    from app.services.erasure_receipt.receipt import build_receipt
    from app.services.erasure_receipt.types import Captured
    from app.services.erasure_receipt.types import ErasureScope

    org_id = db_session.execute(
        text(
            "INSERT INTO organization (uuid, name) VALUES (gen_random_uuid(), 'rv-' || gen_random_uuid()) RETURNING id"
        )
    ).scalar_one()
    _speaker_with_open_review(db_session, normal_user.id, org_id=org_id)
    scope = {
        "user": ErasureScope("user", user_id=normal_user.id),
        "org_member": ErasureScope("org_member", user_id=normal_user.id, organization_id=org_id),
        "organization": ErasureScope("organization", organization_id=org_id),
    }[kind]
    store = {s.key: s for s in stores_for(scope)}[_OPEN_REVIEWS]
    assert store.disposition == "deleted"

    left = store.count(scope, Captured(), db_session)
    assert left == 1
    receipt = build_receipt(scope, Captured(), {_OPEN_REVIEWS: 1}, {_OPEN_REVIEWS: left})
    assert receipt.outcome == "residual" and receipt.residual[_OPEN_REVIEWS] == 1

    repo.void_open_reviews_of_owner(
        db_session,
        user_id=scope.user_id,
        organization_id=scope.organization_id,
    )
    assert store.count(scope, Captured(), db_session) == 0


def test_a_failed_void_is_a_named_erasure_error(db_session, normal_user):
    from sqlalchemy.exc import OperationalError

    _speaker_with_open_review(db_session, normal_user.id)
    with patch(
        "app.services.voiceprint_upgrade.repository.void_open_reviews_of_owner",
        side_effect=OperationalError("UPDATE", {}, Exception("down")),
    ):
        summary = _erase(db_session, normal_user.id)
    assert {
        "stage": "upgrade_reviews",
        "error": "upgrade review void failed (OperationalError)",
    } in (summary["errors"])
    assert summary["complete"] is False
