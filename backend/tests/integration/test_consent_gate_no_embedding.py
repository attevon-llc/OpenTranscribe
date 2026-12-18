"""With consent absent or withdrawn under a required setting, no embedding reaches the index (#1132).

Against the REAL speaker index (OpenSearch) and Postgres, through the same functions the pipeline
uses: ``add_speaker_embedding`` (the per-recording voiceprint, file layer) and
``ProfileEmbeddingService.update_profile_embedding`` / ``store_profile_embedding`` (the averaged
profile voiceprint, profile layer). Each case has a control that MUST write, so a green run is not
the gate refusing everything.

Rows live in the test savepoint; every document this test writes is deleted in ``finally``.
Needs the stack (``OPENSEARCH_PORT`` of an isolated ``--fresh`` stack): pending wave run.
"""

from __future__ import annotations

import math
import uuid
from contextlib import contextmanager

import pytest

import app.core.constants.privacy as privacy_constants
from app.core import privacy_defaults as d
from app.services.privacy import consent_record_queries
from app.services.privacy import consent_service
from app.services.privacy import notices
from app.services.privacy.notices import NoticeRef
from app.services.privacy.policy import clear_write_backstop_cache
from app.services.speakers.profile_embedding_service import ProfileEmbeddingService
from tests.fixtures.privacy_switches import upsert_system_setting
from tests.fixtures.speaker_cleanup_seams import make_file
from tests.fixtures.speaker_cleanup_seams import make_profile
from tests.fixtures.speaker_cleanup_seams import make_speaker

pytestmark = [pytest.mark.integration, pytest.mark.xdist_group("privacy_system_settings")]

DIM = 256


def _unit(seed: int) -> list[float]:
    raw = [math.sin(seed * (i + 1) * 0.37) + (1.0 if i == seed else 0.0) for i in range(DIM)]
    norm = math.sqrt(sum(v * v for v in raw))
    return [v / norm for v in raw]


@pytest.fixture
def world(db_session, normal_user, monkeypatch):
    """One user with a file, a speaker linked to a profile, and the policy reading the test session."""

    @contextmanager
    def _same_session():
        yield db_session

    monkeypatch.setattr("app.db.session_utils.session_scope", _same_session)
    clear_write_backstop_cache()
    media_file = make_file(db_session, normal_user)
    profile = make_profile(db_session, normal_user, f"Pat {uuid.uuid4().hex[:6]}")
    speaker = make_speaker(
        db_session, normal_user, media_file, profile_id=profile.id, display_name=profile.name
    )
    db_session.commit()
    doc_ids = [str(speaker.uuid), f"profile_{profile.uuid}"]
    yield media_file, profile, speaker
    from app.services.privacy.gdpr_voiceprint_erasure import delete_speaker_docs_by_ids

    delete_speaker_docs_by_ids(doc_ids, errors=[], label="test teardown")


def _write_speaker_voice(user, media_file, profile, speaker) -> None:
    from app.services.opensearch_service import add_speaker_embedding

    add_speaker_embedding(
        speaker_id=speaker.id,
        speaker_uuid=str(speaker.uuid),
        user_id=user.id,
        name=speaker.name,
        embedding=_unit(3),
        profile_id=profile.id,
        profile_uuid=str(profile.uuid),
        media_file_id=media_file.id,
    )


def _profile_doc(profile):
    from app.services.opensearch_service.profiles import get_profile_embedding

    return get_profile_embedding(str(profile.uuid))


def test_a_recording_without_consent_gets_no_speaker_voiceprint_when_upload_consent_is_required(
    db_session, normal_user, world
):
    from app.services.opensearch_service import get_speaker_embedding

    media_file, profile, speaker = world
    upsert_system_setting(
        db_session, privacy_constants.PRIVACY_VOICEPRINT_UPLOAD_CONSENT_REQUIRED_KEY, "true"
    )
    db_session.commit()

    _write_speaker_voice(normal_user, media_file, profile, speaker)
    assert get_speaker_embedding(str(speaker.uuid)) is None  # unspecified: refused

    media_file.voiceprint_consent = "granted"
    db_session.commit()
    clear_write_backstop_cache()
    _write_speaker_voice(normal_user, media_file, profile, speaker)
    assert get_speaker_embedding(str(speaker.uuid)) is not None  # the control writes


def test_a_profile_gets_no_averaged_voiceprint_until_consent_is_granted_and_none_after_withdrawal(
    db_session, normal_user, world
):
    media_file, profile, speaker = world
    media_file.voiceprint_consent = "granted"
    db_session.commit()
    _write_speaker_voice(normal_user, media_file, profile, speaker)
    upsert_system_setting(db_session, d.PRIVACY_PROFILE_CONSENT_REQUIRED_KEY, "true")
    db_session.commit()

    # Consent absent: the average is not computed and no profile document is written.
    assert ProfileEmbeddingService.update_profile_embedding(db_session, profile.id) is False
    assert _profile_doc(profile) is None

    # Granted: the same call now writes.
    notice = notices.effective_notice(db_session, d.NOTICE_UPLOAD_STATEMENT)
    consent_service.grant_profile_consent(
        db_session,
        profile,
        purpose="cross_recording_identification",
        method="subject_self",
        notice_ref=NoticeRef(notice.key, notice.version, notice.sha256),
        lawful_basis=None,
        evidence_reference=None,
        actor_user_id=normal_user.id,
        actor_is_admin=False,
    )
    db_session.commit()
    assert ProfileEmbeddingService.update_profile_embedding(db_session, profile.id) is True
    assert _profile_doc(profile) is not None

    # Withdrawn: the document is removed by the purge ``profile_lifecycle.withdraw`` queues (its own
    # test, test_consent_withdraw_purges); what the gate adds is that nothing new can be written.
    from app.services.opensearch_service import remove_profile_embedding

    consent_record_queries.set_profile_consent(db_session, profile.id, "withdrawn", None)
    db_session.commit()
    remove_profile_embedding(str(profile.uuid))
    assert ProfileEmbeddingService.update_profile_embedding(db_session, profile.id) is False
    assert _profile_doc(profile) is None
