"""The export archive builder: every section for the person's scope, nothing of anyone else's."""

from __future__ import annotations

import json
import zipfile
from contextlib import contextmanager
from datetime import UTC
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services.accounts import user_queries
from app.services.privacy import dsr_queries
from app.services.privacy import export_collect_queries as q
from app.services.privacy.export import archive_schema as schema
from app.services.privacy.export import builder
from app.services.privacy.export import collect

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
USER_ID, ORG_ID = 5, 9


def _file_entry(uuid: str) -> schema.FileEntry:
    return schema.FileEntry(
        uuid=uuid,
        filename=f"{uuid}.mp3",
        status="completed",
        duration=1.0,
        voiceprint_consent="granted",
        upload_time=NOW,
        transcript_member=schema.file_transcript_member(uuid),
    )


def _built(uuid: str, *, transcript: str | None = '{"segments": []}', masked=False, exclusions=()):
    return collect.BuiltFile(
        uuid=uuid,
        entry=_file_entry(uuid),
        transcript_json=transcript,
        exclusions=list(exclusions),
        masked=masked,
    )


@pytest.fixture
def world(monkeypatch):
    """Postgres replaced by recorded query stand-ins; every call keeps the scope it was given."""
    w = SimpleNamespace(
        calls=[],
        files=[SimpleNamespace(id=1), SimpleNamespace(id=2)],
        built=[_built("f1"), _built("f2", transcript=None)],
        gone=[(3, "gone-uuid")],
        profile=SimpleNamespace(id=11, user_id=USER_ID),
        user=SimpleNamespace(id=USER_ID),
    )

    @contextmanager
    def scope():
        yield object()

    def record(name, result):
        def fn(*args, **_k):
            w.calls.append((name, args[1:]))
            return result(args) if callable(result) else result

        return fn

    monkeypatch.setattr(builder, "session_scope", scope)
    monkeypatch.setattr(q, "organization_uuid", record("organization_uuid", "org-uuid"))
    monkeypatch.setattr(q, "file_page", record("file_page", lambda _a: w.files))
    monkeypatch.setattr(q, "unavailable_file_page", record("unavailable", lambda _a: w.gone))
    monkeypatch.setattr(q, "profile_page", record("profile_page", []))
    monkeypatch.setattr(q, "conversation_page", record("conversation_page", []))
    monkeypatch.setattr(q, "consent_record_page", record("consent_page", []))
    monkeypatch.setattr(q, "profile_consent_record_page", record("profile_consent", []))
    monkeypatch.setattr(q, "profile_by_id", record("profile_by_id", lambda _a: w.profile))
    monkeypatch.setattr(user_queries, "get_user_by_id", lambda _db, _id: w.user)
    monkeypatch.setattr(dsr_queries, "requests_for_subject_page", record("requests", []))
    monkeypatch.setattr(
        collect,
        "account_entry",
        lambda u: schema.AccountOut(
            uuid="u", email="a@example.org", role="user", is_active=True, email_verified=True
        ),
    )
    monkeypatch.setattr(collect, "iter_built_files", lambda *_a: iter(w.built))
    monkeypatch.setattr(collect, "RedactionResolver", lambda _uid: object())
    monkeypatch.setattr(collect, "profile_entries", lambda _db, _t, rows: [])
    monkeypatch.setattr(collect, "conversation_entries", lambda _db, rows: [])
    return w


def _target(scope="account", organization_id=None, **extra):
    return collect.ExportTarget(
        user_id=USER_ID, user_uuid="u", scope=scope, organization_id=organization_id, **extra
    )


def _build(tmp_path: Path, target) -> tuple[builder.BuildResult, dict]:
    path = tmp_path / "export.zip"
    result = builder.build_archive(target, path, now=NOW)
    with zipfile.ZipFile(path) as z:
        members = {n: z.read(n) for n in z.namelist()}
    return result, members


def test_an_account_archive_holds_every_section_and_the_manifest_last(world, tmp_path):
    result, members = _build(tmp_path, _target())

    assert {"account.json", "manifest.json", "consent_records.jsonl", "requests.jsonl"} <= set(
        members
    )
    assert {schema.file_metadata_member("f1"), schema.file_metadata_member("f2")} <= set(members)
    assert schema.file_transcript_member("f1") in members
    assert schema.file_transcript_member("f2") not in members, "a withheld transcript is absent"
    assert result.counts["files"] == 2 and result.counts["transcripts"] == 1
    manifest = json.loads(members["manifest.json"])
    assert manifest["counts"]["files"] == 2 and manifest["scope"] == "account"
    assert list(members)[-1] == "manifest.json"


def test_every_query_is_scoped_to_the_person_and_their_organization(world, tmp_path):
    _build(tmp_path, _target(scope="org_member", organization_id=ORG_ID))

    paged = [
        c
        for c in world.calls
        if c[0] in {"file_page", "unavailable", "profile_page", "conversation_page", "consent_page"}
    ]
    assert paged, "the paged queries ran"
    assert all(args[:2] == (USER_ID, ORG_ID) for _name, args in paged)


def test_an_org_member_export_carries_no_requests_but_an_account_export_does(world, tmp_path):
    _result, org = _build(tmp_path, _target(scope="org_member", organization_id=ORG_ID))
    _result, account = _build(tmp_path, _target())

    assert "requests.jsonl" not in org
    assert "requests.jsonl" in account
    assert json.loads(org["manifest.json"])["organization_uuid"] == "org-uuid"


def test_unavailable_files_are_named_in_the_manifest_not_dropped_silently(world, tmp_path):
    result, members = _build(tmp_path, _target())

    manifest = json.loads(members["manifest.json"])
    assert {"kind": "file", "uuid": "gone-uuid", "reason": "unavailable"} in manifest["exclusions"]
    assert any(e.uuid == "gone-uuid" for e in result.exclusions)


def test_a_withheld_transcript_exclusion_and_masking_reach_the_manifest(world, tmp_path):
    world.built = [
        _built(
            "f1",
            transcript=None,
            masked=True,
            exclusions=[schema.Exclusion(kind="transcript", uuid="f1", reason="redaction_pending")],
        )
    ]

    result, members = _build(tmp_path, _target())

    manifest = json.loads(members["manifest.json"])
    assert manifest["redaction_applied"] is True and result.redaction_applied is True
    assert {"kind": "transcript", "uuid": "f1", "reason": "redaction_pending"} in manifest[
        "exclusions"
    ]


def test_a_missing_person_is_a_lookup_error_before_anything_is_written(
    world, tmp_path, monkeypatch
):
    monkeypatch.setattr(user_queries, "get_user_by_id", lambda _db, _id: None)

    with pytest.raises(LookupError, match="user_not_found"):
        _build(tmp_path, _target())


def test_a_profile_export_refuses_another_persons_profile(world, tmp_path):
    world.profile = SimpleNamespace(id=11, user_id=USER_ID + 1)

    with pytest.raises(LookupError, match="profile_not_found"):
        _build(tmp_path, _target(scope="profile", profile_id=11, profile_uuid="p"))


def test_a_profile_export_has_no_files_and_one_profile(world, tmp_path, monkeypatch):
    entry = schema.ProfileEntry(
        uuid="p",
        name="Ada",
        consent_state="granted",
        restricted=False,
        voiceprint={"embedding_count": 0, "last_embedding_update": None},
        occurrences=[],
    )
    monkeypatch.setattr(collect, "profile_entries", lambda _db, _t, rows: [entry])

    result, members = _build(tmp_path, _target(scope="profile", profile_id=11, profile_uuid="p"))

    assert result.counts["speaker_profiles"] == 1 and result.counts["files"] == 0
    assert schema.profile_member("p") in members
    assert "account.json" not in members and "requests.jsonl" not in members
    assert not [c for c in world.calls if c[0] == "file_page"]


def test_the_archive_size_cap_is_enforced(world, tmp_path):
    from app.services.privacy.export.writer import ExportTooLargeError

    with pytest.raises(ExportTooLargeError):
        builder.build_archive(_target(), tmp_path / "x.zip", now=NOW, max_bytes=10)
