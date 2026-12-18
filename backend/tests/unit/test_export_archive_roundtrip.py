"""The export archive round-trips: documents -> writer -> ZIP -> the same documents (#1132, #796).

Two halves. Every archive document survives write and read-back through its own model; and every
transcript member is the REAL v2 export, which the existing importer's ``ot_json`` parser reads
back to the source segments (issue #796: "a round trip through the import path is demonstrated").
Nothing secret or vector-shaped may be in an archive document.
"""

from __future__ import annotations

import json
import zipfile
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import NamedTuple
from typing import cast

import pytest
from sqlalchemy.orm import Session

from app.core.privacy_defaults import NOTICE_EU_ART9_EXPLICIT_CONSENT
from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile
from app.models.transcript_segment import TranscriptSegment
from app.models.user import User
from app.schemas.transcript_export_v2 import TranscriptExportV2
from app.services.privacy.export import archive_schema as schema
from app.services.privacy.export import collect
from app.services.privacy.export.writer import ArchiveWriter
from app.services.transcript_import.parsers.base import ParseHints
from app.services.transcript_import.parsers.registry import get_parser
from app.services.transcripts.transcript_export_markdown import MarkdownMeta
from app.services.transcripts.transcript_export_service import build_export_content

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
FILE_UUID = "0192f3a1-0000-7000-8000-000000000001"


def _transcript_json() -> str:
    segments = [
        TranscriptSegment(
            start_time=0.0,
            end_time=2.0,
            text="Good morning everyone.",
            speaker_id=7,
            words=[
                {"word": "Good", "start": 0.0, "end": 0.4},
                {"word": "morning", "start": 0.5, "end": 1.1},
                {"word": "everyone.", "start": 1.2, "end": 2.0},
            ],
        ),
        TranscriptSegment(start_time=2.0, end_time=3.5, text="Morning.", speaker_id=8),
    ]
    speakers = [
        Speaker(id=7, name="SPEAKER_00", display_name="Sarah Chen", verified=True),
        Speaker(id=8, name="SPEAKER_01"),
    ]
    return build_export_content(
        export_format="json",
        segments=segments,
        speakers=speakers,
        comments=[],
        include_comments=True,
        filename="standup.mp3",
        duration=3.5,
        redaction_cfg=None,
        reveal_categories=set(),
        markdown_meta=MarkdownMeta(
            title="Standup", recorded_date="2026-12-01", language="en", file_uuid=FILE_UUID
        ),
    )


class Docs(NamedTuple):
    account: schema.AccountOut
    file: schema.FileEntry
    profile: schema.ProfileEntry
    chat: schema.ChatConversationEntry
    consent: schema.ConsentRecordEntry
    dsr: schema.DsrEntry
    manifest: schema.Manifest


def _documents() -> Docs:
    return Docs(
        account=schema.AccountOut(
            uuid="u1", email="a@example.org", role="user", is_active=True, email_verified=True
        ),
        file=schema.FileEntry(
            uuid=FILE_UUID,
            filename="standup.mp3",
            status="completed",
            duration=3.5,
            tags=[schema.TagOut(name="meeting", source="manual")],
            collections=[schema.CollectionOut(uuid="col1", name="Weekly")],
            voiceprint_consent="granted",
            upload_time=NOW,
            transcript_member=schema.file_transcript_member(FILE_UUID),
        ),  # fmt: skip
        profile=schema.ProfileEntry(
            uuid="p1",
            name="Sarah Chen",
            consent_state="granted",
            restricted=False,
            voiceprint={"embedding_count": 3, "last_embedding_update": None},
            occurrences=[
                schema.ProfileOccurrence(
                    file_uuid=FILE_UUID,
                    speaker_uuid="s1",
                    speaker_label="SPEAKER_00",
                    verified=True,
                )
            ],
        ),  # fmt: skip
        chat=schema.ChatConversationEntry(
            uuid="cv1",
            title="Q",
            messages=[schema.ChatMessageEntry(uuid="m1", role="user", content="hi")],
        ),
        consent=schema.ConsentRecordEntry(
            uuid="c1",
            subject_kind="profile",
            subject_uuid="p1",
            action="grant",
            purpose="cross_recording_identification",
            lawful_basis="explicit_consent",
            method="written_release_on_file",
            notice_key=NOTICE_EU_ART9_EXPLICIT_CONSENT,
            notice_version="1",
            notice_sha256="a" * 64,
            recorded_at=NOW,
        ),  # fmt: skip
        dsr=schema.DsrEntry(
            uuid="d1",
            kind="export",
            status="received",
            channel="self_service",
            received_at=NOW,
            due_at=NOW,
        ),  # fmt: skip
        manifest=schema.Manifest(
            schema_id=schema.EXPORT_SCHEMA,
            schema_version=schema.EXPORT_SCHEMA_VERSION,
            generated_at=NOW,
            scope="account",
            subject_uuid="u1",
            counts={"files": 1},
            exclusions=[schema.Exclusion(kind="file", uuid="x", reason="unavailable")],
            redaction_applied=False,
        ),  # fmt: skip
    )


def _write(path: Path) -> Docs:
    docs = _documents()
    with ArchiveWriter(path) as writer:
        writer.add_model(schema.ACCOUNT_MEMBER, docs.account)
        writer.add_model(schema.file_metadata_member(FILE_UUID), docs.file)
        writer.add_text(schema.file_transcript_member(FILE_UUID), _transcript_json())
        writer.add_model(schema.profile_member("p1"), docs.profile)
        writer.add_model(schema.conversation_member("cv1"), docs.chat)
        writer.add_lines(schema.CONSENT_RECORDS_MEMBER, [docs.consent])
        writer.add_lines(schema.REQUESTS_MEMBER, [docs.dsr])
        writer.add_model(schema.MANIFEST_MEMBER, docs.manifest)
    return docs


def test_every_document_reads_back_equal_through_its_own_model(tmp_path: Path):
    docs = _write(tmp_path / "a.zip")
    with zipfile.ZipFile(tmp_path / "a.zip") as archive:
        read = Docs(
            account=schema.AccountOut.model_validate_json(archive.read(schema.ACCOUNT_MEMBER)),
            file=schema.FileEntry.model_validate_json(
                archive.read(schema.file_metadata_member(FILE_UUID))
            ),
            profile=schema.ProfileEntry.model_validate_json(
                archive.read(schema.profile_member("p1"))
            ),
            chat=schema.ChatConversationEntry.model_validate_json(
                archive.read(schema.conversation_member("cv1"))
            ),
            consent=schema.ConsentRecordEntry.model_validate_json(
                archive.read(schema.CONSENT_RECORDS_MEMBER).splitlines()[0]
            ),
            dsr=schema.DsrEntry.model_validate_json(
                archive.read(schema.REQUESTS_MEMBER).splitlines()[0]
            ),
            manifest=schema.Manifest.model_validate_json(archive.read(schema.MANIFEST_MEMBER)),
        )
    assert read == docs


def test_the_manifest_uses_the_published_wire_name_for_its_schema_field(tmp_path: Path):
    _write(tmp_path / "a.zip")
    with zipfile.ZipFile(tmp_path / "a.zip") as archive:
        manifest = json.loads(archive.read(schema.MANIFEST_MEMBER))
    assert manifest["schema"] == "opentranscribe.account_export"
    assert manifest["schema_version"] == 1
    assert manifest["exclusions"] == [{"kind": "file", "uuid": "x", "reason": "unavailable"}]


def test_the_transcript_member_is_the_v2_export_and_the_importer_reads_it_back(tmp_path: Path):
    _write(tmp_path / "a.zip")
    with zipfile.ZipFile(tmp_path / "a.zip") as archive:
        raw = archive.read(schema.file_transcript_member(FILE_UUID))

    document = TranscriptExportV2.model_validate_json(raw)
    assert [s.text for s in document.segments] == ["Good morning everyone.", "Morning."]

    parsed = get_parser("ot_json").parse(raw, hints=ParseHints())
    assert [(t.start, t.end, t.text) for t in parsed.turns] == [
        (0.0, 2.0, "Good morning everyone."),
        (2.0, 3.5, "Morning."),
    ]
    assert [t.speaker for t in parsed.turns] == ["SPEAKER_00", "SPEAKER_01"]
    assert parsed.declared.speaker_display_names == {"SPEAKER_00": "Sarah Chen"}
    assert parsed.declared.language == "en"
    assert parsed.timing.is_real


FORBIDDEN = (
    "password",
    "hashed",
    "token",
    "secret",
    "mfa",
    "api_key",
    "embedding_vector",
    "vector",
)


def test_no_archive_model_has_a_field_that_could_carry_a_secret_or_a_vector():
    for model in (
        schema.AccountOut, schema.FileEntry, schema.ProfileEntry, schema.ChatConversationEntry,
        schema.ConsentRecordEntry, schema.DsrEntry, schema.Manifest,
    ):  # fmt: skip
        names = " ".join(model.model_fields).lower()
        assert not any(word in names for word in FORBIDDEN), model.__name__


def test_the_account_document_copies_only_the_allowlisted_fields():
    user = User(
        uuid="0192f3a1-0000-7000-8000-0000000000aa",
        email="a@example.org",
        hashed_password="$argon2id$SECRETHASH",
        full_name="A",
        role="user",
        is_active=True,
        email_verified=True,
    )
    dumped = collect.account_entry(user).model_dump_json()
    assert "SECRETHASH" not in dumped
    assert set(json.loads(dumped)) == set(schema.AccountOut.model_fields)


def test_a_profile_is_described_never_exported_as_a_vector(monkeypatch):
    profile = SpeakerProfile(
        id=1, uuid="0192f3a1-0000-7000-8000-0000000000bb", name="Sarah", embedding_count=4,
        consent_state="granted", restricted_at=None,
    )  # fmt: skip
    monkeypatch.setattr(collect.q, "occurrences_by_profile", lambda db, ids, user_id: {})
    target = collect.ExportTarget(user_id=1, user_uuid="u", scope="account")

    (entry,) = collect.profile_entries(cast(Session, None), target, [profile])

    assert entry.voiceprint == {"embedding_count": 4, "last_embedding_update": None}
    assert entry.restricted is False
