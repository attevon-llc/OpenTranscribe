"""``update_profile_embedding`` is the ONE writer of ``speaker_profile.voice_state``.

``needs_sample`` when the stored embedding must go because no member voice is left (no members,
or no member with a vector under ``strict``); ``ok`` when a new average is written. A later
upload that adds a member therefore restores ``ok`` with no extra code.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.services.speakers import profile_embedding_service as pes
from app.services.speakers.profile_embedding_service import ProfileEmbeddingRecomputeError
from app.services.speakers.profile_embedding_service import ProfileEmbeddingService

pytestmark = pytest.mark.unit


def _profile_with_member(db, user_id: int) -> int:
    profile_id = db.execute(
        text(
            "INSERT INTO speaker_profile (uuid, user_id, name) VALUES (gen_random_uuid(), :u, 'P') RETURNING id"
        ),
        {"u": user_id},
    ).scalar_one()
    file_id = db.execute(
        text(
            "INSERT INTO media_file (user_id, filename, storage_path, file_size, content_type, status) "
            "VALUES (:u, 'f.wav', 'vs/' || gen_random_uuid(), 1, 'audio/wav', 'completed') RETURNING id"
        ),
        {"u": user_id},
    ).scalar_one()
    db.execute(
        text(
            "INSERT INTO speaker (user_id, media_file_id, name, profile_id) VALUES (:u, :f, 'S', :p)"
        ),
        {"u": user_id, "f": file_id, "p": profile_id},
    )
    return int(profile_id)


def _state(db, profile_id: int) -> str:
    return str(
        db.execute(
            text("SELECT voice_state FROM speaker_profile WHERE id = :p"), {"p": profile_id}
        ).scalar_one()
    )


def test_no_member_vector_under_strict_marks_needs_sample(monkeypatch, db_session, normal_user):
    profile_id = _profile_with_member(db_session, normal_user.id)
    monkeypatch.setattr(pes, "_member_embeddings", lambda members, pid: [])
    with pytest.raises(ProfileEmbeddingRecomputeError):
        ProfileEmbeddingService.update_profile_embedding(db_session, profile_id, strict=True)
    assert _state(db_session, profile_id) == "needs_sample"


def test_a_written_average_restores_ok(monkeypatch, db_session, normal_user):
    profile_id = _profile_with_member(db_session, normal_user.id)
    db_session.execute(
        text("UPDATE speaker_profile SET voice_state = 'needs_sample' WHERE id = :p"),
        {"p": profile_id},
    )
    monkeypatch.setattr(pes, "_member_embeddings", lambda members, pid: [[1.0] + [0.0] * 255])
    monkeypatch.setattr(pes, "_store_profile_embedding_to_opensearch", lambda **kw: True)
    assert ProfileEmbeddingService.update_profile_embedding(db_session, profile_id) is True
    assert _state(db_session, profile_id) == "ok"


def test_a_refused_write_does_not_claim_ok(monkeypatch, db_session, normal_user):
    profile_id = _profile_with_member(db_session, normal_user.id)
    db_session.execute(
        text("UPDATE speaker_profile SET voice_state = 'needs_sample' WHERE id = :p"),
        {"p": profile_id},
    )
    monkeypatch.setattr(pes, "_member_embeddings", lambda members, pid: [[1.0] + [0.0] * 255])
    monkeypatch.setattr(pes, "_store_profile_embedding_to_opensearch", lambda **kw: False)
    ProfileEmbeddingService.update_profile_embedding(db_session, profile_id)
    assert _state(db_session, profile_id) == "needs_sample"


def test_a_profile_left_with_no_members_needs_a_sample(monkeypatch, db_session, normal_user):
    profile_id = _profile_with_member(db_session, normal_user.id)
    db_session.execute(
        text("UPDATE speaker SET profile_id = NULL WHERE profile_id = :p"), {"p": profile_id}
    )
    monkeypatch.setattr(pes, "_clear_profile_embedding_from_opensearch", lambda uuid: None)
    ProfileEmbeddingService.update_profile_embedding(db_session, profile_id)
    assert _state(db_session, profile_id) == "needs_sample"
