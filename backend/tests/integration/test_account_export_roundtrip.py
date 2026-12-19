"""A seeded account is exported through the real queries and read back (#796, #1132). Needs Postgres.

The builder runs against the test's rolled-back session (its ``session_scope`` is pointed at it),
writes a real ZIP, and the test reads that ZIP the way a person or the importer would: counts
equal the rows, the quarantined file is left out and listed, another person's data and every
seeded secret are absent, and every transcript member parses through the existing importer.
Storage is not touched here: the MinIO upload and presigned download are the pending wave run.
"""

from __future__ import annotations

import contextlib
import json
import uuid
import zipfile
from datetime import UTC
from datetime import datetime
from pathlib import Path

import pytest

from app.core.privacy_defaults import NOTICE_UPLOAD_STATEMENT
from app.models.chat import ChatConversation
from app.models.chat import ChatMessage
from app.models.collection import Collection
from app.models.collection import CollectionMember
from app.models.comment import Comment
from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile
from app.models.transcript_segment import TranscriptSegment
from app.services.privacy import consent_record_queries as consent
from app.services.privacy import dsr_queries
from app.services.privacy.export import archive_schema as schema
from app.services.privacy.export import builder
from app.services.privacy.export.collect import ExportTarget
from app.services.transcript_import.parsers.base import ParseHints
from app.services.transcript_import.parsers.registry import get_parser
from tests.fixtures.tag_world import attach
from tests.fixtures.tag_world import join
from tests.fixtures.tag_world import make_file
from tests.fixtures.tag_world import make_org
from tests.fixtures.tag_world import make_tag
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.integration

SECRET_HASH = "$argon2id$SEEDED-PASSWORD-HASH-1d4f"
NOW = datetime(2026, 12, 9, tzinfo=UTC)


@pytest.fixture
def shared_session(db_session, monkeypatch):
    @contextlib.contextmanager
    def scope():
        yield db_session

    monkeypatch.setattr(builder, "session_scope", scope)
    return db_session


def _transcribe(db, media, speaker_name="SPEAKER_00", text="Hello from the seeded file."):
    speaker = Speaker(
        user_id=media.user_id, media_file_id=media.id, name=speaker_name, display_name="Sam"
    )
    db.add(speaker)
    db.flush()
    db.add(
        TranscriptSegment(
            media_file_id=media.id, speaker_id=speaker.id, start_time=0.0, end_time=2.0, text=text
        )
    )
    db.flush()
    return speaker


@pytest.fixture
def world(shared_session):
    db = shared_session
    user = make_user(db, "exp")
    user.hashed_password = SECRET_HASH
    other = make_user(db, "other")
    org = make_org(db, "exp")
    join(db, org, user)

    personal = make_file(db, user)
    in_org = make_file(db, user, org_id=org.id)
    hidden = make_file(db, user)
    hidden.is_quarantined = True
    stranger = make_file(db, other)
    for media in (personal, in_org, stranger):
        _transcribe(db, media)

    tag = make_tag(db, "weekly", user_id=user.id)
    attach(db, personal, tag)
    collection = Collection(name="Mine", user_id=user.id)
    db.add(collection)
    db.flush()
    db.add(CollectionMember(collection_id=collection.id, media_file_id=personal.id))
    db.add(Comment(media_file_id=personal.id, user_id=user.id, text="my note", timestamp=1.0))
    db.add(Comment(media_file_id=personal.id, user_id=other.id, text="THEIR NOTE", timestamp=1.5))

    profile = SpeakerProfile(user_id=user.id, name="Sam Profile", embedding_count=3)
    db.add(profile)
    db.flush()
    consent.insert_record(
        db,
        subject_kind="profile",
        speaker_profile_id=profile.id,
        subject_uuid=profile.uuid,
        action="grant",
        purpose="cross_recording_identification",
        lawful_basis="consent",
        method="subject_self",
        notice_key=NOTICE_UPLOAD_STATEMENT,
        notice_version="1",
        notice_sha256="c" * 64,
        recorded_by_user_id=user.id,
    )
    conversation = ChatConversation(user_id=user.id, title="Standup chat")
    db.add(conversation)
    db.flush()
    db.add(ChatMessage(conversation_id=conversation.id, role="user", content="what was decided?"))
    dsr_queries.insert_request(
        db,
        kind="export",
        channel="self_service",
        subject_user_id=user.id,
        subject_user_uuid=user.uuid,
        due_at=NOW,
    )
    db.flush()
    return {"user": user, "org": org, "files": (personal, in_org, hidden), "profile": profile}


def _build(world, tmp_path: Path, **over) -> tuple[zipfile.ZipFile, builder.BuildResult]:
    user = world["user"]
    target = ExportTarget(user_id=user.id, user_uuid=str(user.uuid), **{"scope": "account", **over})
    path = tmp_path / "export.zip"
    result = builder.build_archive(target, path, now=NOW)
    return zipfile.ZipFile(path), result


def test_the_account_archive_holds_what_the_database_holds_and_lists_what_it_leaves_out(
    world, tmp_path
):
    archive, result = _build(world, tmp_path)
    personal, in_org, hidden = world["files"]
    manifest = schema.Manifest.model_validate_json(archive.read(schema.MANIFEST_MEMBER))

    assert manifest.counts["files"] == 2
    assert manifest.counts["speaker_profiles"] == 1
    assert manifest.counts["chat_conversations"] == 1
    assert manifest.counts["consent_records"] == 1
    assert manifest.counts["requests"] == 1
    assert [(e.kind, e.uuid, e.reason) for e in manifest.exclusions] == [
        ("file", str(hidden.uuid), "unavailable")
    ]
    names = set(archive.namelist())
    assert schema.file_metadata_member(str(personal.uuid)) in names
    assert schema.file_metadata_member(str(in_org.uuid)) in names
    assert not any(str(hidden.uuid) in name for name in names)
    assert result.archive.size_bytes == (tmp_path / "export.zip").stat().st_size


def test_no_secret_and_nobody_elses_data_is_in_any_member(world, tmp_path):
    archive, _ = _build(world, tmp_path)
    everything = "\n".join(archive.read(n).decode() for n in archive.namelist())

    assert SECRET_HASH not in everything
    assert "THEIR NOTE" not in everything
    assert "my note" in everything
    assert world["user"].email in archive.read(schema.ACCOUNT_MEMBER).decode()


def test_every_transcript_in_the_archive_re_imports(world, tmp_path):
    archive, _ = _build(world, tmp_path)
    transcripts = [n for n in archive.namelist() if n.endswith("/transcript.json")]

    assert len(transcripts) == 2
    for name in transcripts:
        parsed = get_parser("ot_json").parse(archive.read(name), hints=ParseHints())
        assert [t.text for t in parsed.turns] == ["Hello from the seeded file."]


def test_file_metadata_carries_its_tags_and_own_collections(world, tmp_path):
    archive, _ = _build(world, tmp_path)
    personal = world["files"][0]
    entry = schema.FileEntry.model_validate_json(
        archive.read(schema.file_metadata_member(str(personal.uuid)))
    )

    assert [t.name for t in entry.tags] == ["weekly"]
    assert [c.name for c in entry.collections] == ["Mine"]
    assert entry.transcript_member == schema.file_transcript_member(str(personal.uuid))


def test_the_profile_is_described_by_count_with_no_vector(world, tmp_path):
    archive, _ = _build(world, tmp_path)
    profile = world["profile"]
    entry = schema.ProfileEntry.model_validate_json(
        archive.read(schema.profile_member(str(profile.uuid)))
    )
    assert entry.voiceprint["embedding_count"] == 3
    document = json.loads(archive.read(schema.profile_member(str(profile.uuid))))
    assert set(document["voiceprint"]) == {"embedding_count", "last_embedding_update"}
    assert not any(isinstance(v, list) and v and isinstance(v[0], float) for v in document.values())


def test_an_organization_member_export_holds_only_rows_stamped_with_that_organization(
    world, tmp_path
):
    archive, _ = _build(world, tmp_path, scope="org_member", organization_id=world["org"].id)
    manifest = schema.Manifest.model_validate_json(archive.read(schema.MANIFEST_MEMBER))
    in_org = world["files"][1]

    assert manifest.counts["files"] == 1
    assert schema.file_metadata_member(str(in_org.uuid)) in archive.namelist()
    assert manifest.organization_uuid == str(world["org"].uuid)
    assert schema.REQUESTS_MEMBER not in archive.namelist()


def test_a_profile_export_is_that_profile_only(world, tmp_path):
    profile = world["profile"]
    archive, _ = _build(
        world, tmp_path, scope="profile", profile_id=profile.id, profile_uuid=str(profile.uuid)
    )
    manifest = schema.Manifest.model_validate_json(archive.read(schema.MANIFEST_MEMBER))

    assert manifest.scope == "profile" and manifest.profile_uuid == str(profile.uuid)
    assert manifest.counts["consent_records"] == 1
    assert not [n for n in archive.namelist() if n.startswith("files/")]


def test_another_persons_profile_cannot_be_exported_through_a_target_of_someone_else(
    world, shared_session, tmp_path
):
    other = make_user(shared_session, "thief")
    foreign = SpeakerProfile(user_id=other.id, name=f"foreign-{uuid.uuid4().hex[:6]}")
    shared_session.add(foreign)
    shared_session.flush()
    target = ExportTarget(
        user_id=world["user"].id,
        user_uuid=str(world["user"].uuid),
        scope="profile",
        profile_id=foreign.id,
        profile_uuid=str(foreign.uuid),
    )

    with pytest.raises(LookupError):
        builder.build_archive(target, tmp_path / "x.zip", now=NOW)
