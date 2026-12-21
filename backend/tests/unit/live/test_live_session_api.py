"""``/api/live/*``: the gates in the plan's order, the token it mints and the rows it writes.

Real Postgres (``scripts/test/run-backend-tests.sh --throwaway-db``). The engine is the one
substitute: a fake client answers ``AdminService.Capacity`` with a real ``CapacityResponse``. The v0.8.0 live transcription design notes.
"""

from __future__ import annotations

import uuid as uuid_pkg
from typing import Any

import pytest
from sqlalchemy import Select
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy import text
from sqlalchemy.orm import Session

import app.core.constants.accounts as accounts_constants
import app.core.constants.live as live_constants
import app.core.constants.privacy as privacy_constants
from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.core.enums import FileStatus
from app.engine_client import http_auth
from app.engine_client._gen import engine_pb2 as pb
from app.models.live_session import LiveSession
from app.models.media import MediaFile
from app.services.live import engine_pick
from app.services.live import tokens
from tests.fixtures.privacy_switches import upsert_system_setting
from tests.fixtures.service_tokens import bearer
from tests.fixtures.service_tokens import make_service_account
from tests.fixtures.service_tokens import make_token

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("legal_processing_gate_settings")]

SESSIONS = "/api/live/sessions"
TERMS = "opentranscribe-terms-of-use"


class _FakeEngine:
    def __init__(self) -> None:
        self.reply = pb.CapacityResponse(
            engine_id="9b2e6c1e-process-uuid",
            live_slots_free=2,
            features=["live.parakeet", "live.whisper"],
        )

    def capacity_reply(self) -> pb.CapacityResponse:
        return self.reply


@pytest.fixture
def engine(monkeypatch) -> _FakeEngine:
    fake = _FakeEngine()
    monkeypatch.setattr(engine_pick, "get_client", lambda: fake)
    return fake


@pytest.fixture(autouse=True)
def keys(tmp_path, monkeypatch):
    """A private key for the token and a secret for the fairness HMAC."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key_file = tmp_path / "live.key.pem"
    key_file.write_bytes(
        Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    secret_file = tmp_path / "secret"
    secret_file.write_text("test-internal-secret\n")
    monkeypatch.setenv(tokens.KEY_FILE_ENV, str(key_file))
    monkeypatch.setenv(http_auth.AUTH_FILE_ENV, str(secret_file))
    monkeypatch.setattr(tokens, "_cached", None)
    http_auth._read.cache_clear()


def _start(client, auth_headers, **body):
    return client.post(SESSIONS, json={"language": "en", **body}, headers=auth_headers)


def _setting(db, key, value):
    # An upsert: a shared stack's database may already hold the key committed (an admin or an
    # e2e journey set it), and a blind INSERT collides with system_settings_key_key.
    upsert_system_setting(db, key, value)


def _claims(response):
    return tokens.decode_live_token(response.json()["token"])


#: The sessions that were on the database before the test: a stack that ran a live session holds
#: its own, and a count of every row would read them as the request's.
_EXISTING: set[uuid_pkg.UUID] = set()


def _remember_existing_sessions(db: Session) -> None:
    _EXISTING.clear()
    _EXISTING.update(db.execute(select(LiveSession.uuid)).scalars())


@pytest.fixture(autouse=True)
def _existing_sessions(db_session):
    _remember_existing_sessions(db_session)


def _created[Q: Select[Any]](query: Q) -> Q:
    """Narrow a ``live_session`` query to the sessions this test created."""
    return query.where(LiveSession.uuid.not_in(_EXISTING)) if _EXISTING else query


def _session_count(db: Session) -> int:
    return int(db.execute(_created(select(func.count()).select_from(LiveSession))).scalar_one())


def _only_session(db: Session) -> LiveSession:
    return db.execute(_created(select(LiveSession))).scalar_one()


def test_a_session_already_on_the_database_is_not_the_requests(
    client, auth_headers, db_session, engine, normal_user
):
    """A stack that ran a live session holds its row; refusals are judged on the new rows only."""
    file_id = db_session.execute(
        text(
            "INSERT INTO media_file (uuid, user_id, filename, storage_path, file_size, content_type, live) "
            "VALUES (gen_random_uuid(), :uid, 'already-live', 'stack/live', 1, 'audio/wav', true) "
            "RETURNING id"
        ),
        {"uid": normal_user.id},
    ).scalar_one()
    db_session.execute(
        text(
            "INSERT INTO live_session (uuid, media_file_id, user_id, engine_id, state, language, "
            "engine_requested, engine_resolved) "
            "VALUES (gen_random_uuid(), :fid, :uid, 'e', 'ended', 'en', 'auto', 'parakeet')"
        ),
        {"fid": file_id, "uid": normal_user.id},
    )
    _remember_existing_sessions(db_session)
    engine.reply.live_slots_free = 0

    assert _start(client, auth_headers).status_code == 503

    assert _session_count(db_session) == 0


# --- a service token is refused on every route -------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", SESSIONS),
        ("post", f"{SESSIONS}/0190c9a2-0000-7000-8000-0000000000aa/token"),
        ("get", f"{SESSIONS}/0190c9a2-0000-7000-8000-0000000000aa"),
        ("post", f"{SESSIONS}/0190c9a2-0000-7000-8000-0000000000aa/recover"),
        ("get", "/api/live/engines"),
    ],
)
def test_a_service_token_gets_403_on_every_live_route(client, db_session, engine, method, path):
    account = make_service_account(db_session)
    _row, raw = make_token(db_session, account)

    response = getattr(client, method)(path, headers=bearer(raw))

    assert response.status_code == 403, response.text
    assert response.json()["detail"]["code"] == "service_token_route_not_permitted"
    assert _session_count(db_session) == 0


# --- the happy path -----------------------------------------------------------------------


def test_a_session_is_created_with_a_verifiable_token_and_its_rows(
    client, auth_headers, db_session, engine
):
    response = _start(client, auth_headers, engine="parakeet", title="Standup")

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["ws_url"] == "/engine/ot-engine/v1/live"
    assert body["subprotocol"] == "ot-live.v1"
    assert body["engine_id"] == "ot-engine"
    assert body["engines_available"] == ["parakeet", "whisper"]
    claims = _claims(response)
    assert claims.sid == body["session_uuid"]
    assert claims.fid == body["file_uuid"]
    assert claims.eng == "ot-engine"
    assert claims.engs == ("parakeet", "whisper")
    assert claims.lang == "en"
    assert claims.exp - claims.iat <= 60
    assert len(claims.fk) == 32

    row = _only_session(db_session)
    assert (row.state, row.engine_requested, row.engine_resolved) == (
        "minted",
        "parakeet",
        "parakeet",
    )
    media = db_session.get(MediaFile, row.media_file_id)
    assert media.live is True
    assert media.status == FileStatus.PROCESSING
    assert media.title == "Standup"


def test_auto_prefers_the_operator_default_then_the_fastest_offered(
    client, auth_headers, db_session, engine
):
    first = _start(client, auth_headers)
    assert first.status_code == 201
    row = _only_session(db_session)
    assert row.engine_resolved == "parakeet"

    row.state = "ended"
    _setting(db_session, live_constants.LIVE_DEFAULT_ENGINE_KEY, "whisper")
    second = _start(client, auth_headers)

    assert second.status_code == 201
    resolved = db_session.execute(
        _created(select(LiveSession.engine_resolved).where(LiveSession.state == "minted"))
    ).scalar_one()
    assert resolved == "whisper"


# --- the gates, in order ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("local_model", "wm"),
    [
        ("small", "whisper-small"),
        ("large-v3-turbo", "whisper-large-v3-turbo"),
        ("parakeet-tdt-0.6b-v3", None),
    ],
)
def test_the_token_names_the_deployments_chosen_whisper_model(
    client, auth_headers, db_session, engine, local_model, wm
):
    """``wm`` is ``asr.local_model`` as the engine names it: live Whisper captions run on it and
    the streaming model loads only beside it. A Parakeet choice names none (the engine's own)."""
    _setting(db_session, "asr.local_model", local_model)

    response = _start(client, auth_headers)

    assert response.status_code == 201, response.text
    assert _claims(response).wm == wm


@pytest.mark.parametrize(
    ("family", "local_model", "wm", "pm"),
    [
        ("whisper", "small", "whisper-small", None),
        ("parakeet", "small", "whisper-small", ""),
        ("parakeet", "parakeet-tdt-0.6b-v2", None, "parakeet-tdt-0_6b-v2"),
        ("auto", "small", "whisper-small", ""),
    ],
)
def test_the_token_names_every_chosen_file_model_of_the_users_family(
    client, auth_headers, db_session, engine, family, local_model, wm, pm
):
    """``pm`` names the chosen Parakeet model when the user's files run on Parakeet (empty: the
    engine's default one), so a live session keeps it as it keeps ``wm``."""
    _setting(db_session, "transcription.default_asr_family", family)
    _setting(db_session, "asr.local_model", local_model)

    claims = _claims(_start(client, auth_headers))

    assert (claims.wm, claims.pm) == (wm, pm)


def test_live_off_answers_403_before_anything_else(client, auth_headers, db_session, engine):
    _setting(db_session, live_constants.LIVE_ENABLED_KEY, "false")

    response = _start(client, auth_headers)

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "live_disabled"
    assert _session_count(db_session) == 0


def test_the_legal_gate_answers_403_and_writes_nothing(client, auth_headers, db_session, engine):
    _setting(db_session, accounts_constants.LEGAL_PROCESSING_REQUIRED_KEYS_KEY, TERMS)

    response = _start(client, auth_headers)

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "legal_acceptance_required"
    assert _session_count(db_session) == 0


def test_the_per_user_cap_answers_409(client, auth_headers, db_session, engine):
    assert _start(client, auth_headers).status_code == 201

    second = _start(client, auth_headers)

    assert second.status_code == 409
    assert second.json()["detail"]["code"] == "live_session_cap"
    assert _session_count(db_session) == 1


def test_a_finished_session_does_not_count_against_the_cap(
    client, auth_headers, db_session, engine
):
    assert _start(client, auth_headers).status_code == 201
    _only_session(db_session).state = "ended"
    db_session.flush()

    assert _start(client, auth_headers).status_code == 201


def test_no_free_slot_answers_503_with_retry_after_and_writes_nothing(
    client, auth_headers, db_session, engine
):
    engine.reply.live_slots_free = 0

    response = _start(client, auth_headers)

    assert response.status_code == 503
    assert response.headers["Retry-After"] == str(engine_pick.RETRY_AFTER_S)
    assert _session_count(db_session) == 0


def test_a_full_kind_answers_503_while_another_kind_still_has_a_slot(
    client, auth_headers, db_session, engine
):
    engine.reply.live_slots_free = 1
    engine.reply.live_slots_free_by_kind["parakeet"] = 0
    engine.reply.live_slots_free_by_kind["whisper"] = 1

    parakeet = _start(client, auth_headers, engine="parakeet")
    whisper = _start(client, auth_headers, engine="whisper")

    assert parakeet.status_code == 503
    assert whisper.status_code == 201
    assert _session_count(db_session) == 1


def test_a_named_engine_cannot_take_automatic_language_detection(
    client, auth_headers, db_session, engine
):
    response = _start(client, auth_headers, engine="parakeet", language="auto")

    assert response.status_code == 422
    assert _session_count(db_session) == 0


def test_an_engine_the_catalog_does_not_offer_answers_422(client, auth_headers, db_session, engine):
    response = _start(client, auth_headers, engine="nvidia_streaming")

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "live_engine_not_offered"
    assert _session_count(db_session) == 0


def test_an_unreachable_engine_answers_503(client, auth_headers, monkeypatch):
    from app.engine_client.errors import EngineError

    def _down():
        raise EngineError("down", status="UNAVAILABLE")

    monkeypatch.setattr(
        engine_pick, "get_client", lambda: type("C", (), {"capacity_reply": staticmethod(_down)})()
    )

    response = _start(client, auth_headers)

    assert response.status_code == 503
    assert "Retry-After" in response.headers


# --- the privacy claims -------------------------------------------------------------------


def test_vp_is_true_and_a_match_is_a_suggestion_by_default(client, auth_headers, engine):
    claims = _claims(_start(client, auth_headers))

    assert (claims.vp, claims.idp, claims.txt) == (True, "suggestion_only", "live")


def test_an_administrator_raises_the_display_to_the_unconfirmed_name(
    client, auth_headers, db_session, engine
):
    _setting(db_session, live_constants.LIVE_IDENTITY_DISPLAY_KEY, "follow_batch")

    claims = _claims(_start(client, auth_headers))

    assert (claims.vp, claims.idp) == (True, "name_unconfirmed")


def test_vp_is_false_when_the_instance_switched_voiceprints_off(
    client, auth_headers, db_session, engine
):
    _setting(db_session, privacy_constants.PRIVACY_VOICEPRINT_MATCHING_KEY, "false")

    claims = _claims(_start(client, auth_headers))

    assert claims.vp is False
    assert claims.idp == "suggestion_only"


def test_vp_is_false_for_a_file_the_user_declined_voiceprints_on(client, auth_headers, engine):
    claims = _claims(_start(client, auth_headers, voiceprint_consent="declined"))

    assert claims.vp is False


def test_the_identity_setting_never_outranks_a_batch_that_forbids_voiceprints(
    client, auth_headers, db_session, engine
):
    _setting(db_session, live_constants.LIVE_IDENTITY_DISPLAY_KEY, "follow_batch")
    _setting(db_session, privacy_constants.PRIVACY_VOICEPRINT_MATCHING_KEY, "false")

    claims = _claims(_start(client, auth_headers))

    assert (claims.vp, claims.idp) == (False, "suggestion_only")


def test_a_forced_redaction_withholds_the_live_captions(client, auth_headers, db_session, engine):
    _setting(db_session, "redaction.force_pii", "true")

    response = _start(client, auth_headers)

    assert response.json()["captions"] == "after_session"
    assert _claims(response).txt == "after_session"


# --- a fresh token, status, engines --------------------------------------------------------


def test_a_token_can_be_reissued_for_a_session_that_has_not_opened(client, auth_headers, engine):
    created = _start(client, auth_headers).json()

    response = client.post(f"{SESSIONS}/{created['session_uuid']}/token", headers=auth_headers)

    assert response.status_code == 200, response.text
    fresh = tokens.decode_live_token(response.json()["token"])
    assert fresh.sid == created["session_uuid"]
    assert fresh.jti != tokens.decode_live_token(created["token"]).jti


def test_a_token_is_not_reissued_once_the_session_opened(client, auth_headers, db_session, engine):
    created = _start(client, auth_headers).json()
    _only_session(db_session).state = "open"
    db_session.flush()

    response = client.post(f"{SESSIONS}/{created['session_uuid']}/token", headers=auth_headers)

    assert response.status_code == 409


def test_a_strangers_session_is_a_404_for_status_and_token(
    client, auth_headers, db_session, admin_token_headers, engine
):
    created = _start(client, auth_headers).json()
    other = admin_token_headers

    assert client.get(f"{SESSIONS}/{created['session_uuid']}", headers=other).status_code == 404
    assert (
        client.post(f"{SESSIONS}/{created['session_uuid']}/token", headers=other).status_code == 404
    )


def test_status_reports_the_state_and_the_file(client, auth_headers, engine):
    created = _start(client, auth_headers).json()

    response = client.get(f"{SESSIONS}/{created['session_uuid']}", headers=auth_headers)

    assert response.status_code == 200
    assert response.json() == {
        "state": "minted",
        "end_reason": None,
        "file_uuid": created["file_uuid"],
        "duration_s": None,
    }


def test_the_engine_list_marks_what_the_engine_offers(client, auth_headers, engine):
    response = client.get("/api/live/engines", headers=auth_headers)

    assert response.status_code == 200
    rows = {row["engine"]: row for row in response.json()}
    assert rows["parakeet"]["installed"] is True
    assert rows["parakeet"]["capacity_free"] == 2
    assert rows["nvidia_streaming"]["installed"] is False
    assert rows["nvidia_streaming"]["capacity_free"] == 0


def test_the_engine_list_reports_each_kinds_own_free_slots(client, auth_headers, engine):
    engine.reply.live_slots_free_by_kind["parakeet"] = 0
    engine.reply.live_slots_free_by_kind["whisper"] = 1

    rows = {
        row["engine"]: row for row in client.get("/api/live/engines", headers=auth_headers).json()
    }

    assert rows["parakeet"]["capacity_free"] == 0
    assert rows["whisper"]["capacity_free"] == 1


# --- the transitions the engine's calls drive ----------------------------------------------


def _created_row(client, auth_headers, db_session: Session) -> LiveSession:
    assert _start(client, auth_headers).status_code == 201
    row: LiveSession = _only_session(db_session)
    return row


def test_the_first_heartbeat_opens_a_session_and_later_ones_only_touch_it(
    client, auth_headers, db_session, engine
):
    from app.services.live import sessions

    row = _created_row(client, auth_headers, db_session)
    assert sessions.mark_open(db_session, row.uuid) is True
    db_session.refresh(row)
    opened_at = row.opened_at
    assert (row.state, opened_at is not None) == ("open", True)

    assert sessions.mark_open(db_session, row.uuid) is True
    db_session.refresh(row)
    assert row.opened_at == opened_at, "opened_at is the first heartbeat, never moved"


def test_a_session_ends_once_and_only_from_minted_or_open(client, auth_headers, db_session, engine):
    from app.services.live import sessions

    row = _created_row(client, auth_headers, db_session)

    assert sessions.mark_ending(db_session, row.uuid, "stop") is True
    assert sessions.mark_ending(db_session, row.uuid, "max_duration") is False
    assert sessions.mark_open(db_session, row.uuid) is False, "an ending session never reopens"
    db_session.refresh(row)
    assert (row.state, row.end_reason) == ("ending", "stop")


# --- recover from the browser's backup ----------------------------------------------------


def _wav() -> bytes:
    import io
    import wave

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(b"\x00\x00" * 8000)
    return buffer.getvalue()


class _Backup:
    """The object store and the batch dispatch the recovery route reaches."""

    def __init__(self) -> None:
        self.stored: list[str] = []
        self.removed: list[str] = []
        self.discarded: list[str] = []
        self.dispatched: list[str] = []
        self.on_store = lambda: None


@pytest.fixture
def backup(monkeypatch) -> _Backup:
    import app.services.storage.object_controls as object_controls_minio_service
    from app.api.endpoints.files import upload as upload_module
    from app.api.endpoints.live import live as live_endpoint
    from app.services.live import archive_recovery
    from app.services.live import finalise

    fake = _Backup()

    def store(spool, size, path, content_type):
        fake.stored.append(path)
        fake.on_store()

    monkeypatch.setattr(upload_module, "upload_file_to_storage", store)
    monkeypatch.setattr(
        object_controls_minio_service,
        "remove_object_reported",
        lambda bucket, key: fake.removed.append(key),
    )
    monkeypatch.setattr(archive_recovery, "discard_engine_archive", fake.discarded.append)

    def dispatch(file_uuid: str) -> str:
        fake.dispatched.append(file_uuid)
        return "task"

    monkeypatch.setattr(
        live_endpoint,
        "PORTS",
        finalise.Ports(live_endpoint.PORTS.save_draft, dispatch, live_endpoint.PORTS.assemble),
    )
    return fake


def _recover(client, auth_headers, session_uuid, content=None, name="backup.wav", mime="audio/wav"):
    body = _wav() if content is None else content
    return client.post(
        f"{SESSIONS}/{session_uuid}/recover",
        files={"file": (name, body, mime)},
        headers=auth_headers,
    )


def _open_with_text(client, auth_headers, db_session, engine, state="open"):
    created = _start(client, auth_headers).json()
    row = _only_session(db_session)
    row.state = state
    db_session.flush()
    from app.services.live import checkpoints
    from app.services.live.draft import DraftSegment

    checkpoints.record_checkpoint(
        db_session,
        created["session_uuid"],
        checkpoints.Checkpoint(
            seq=1,
            duration_s=30.0,
            segments=(DraftSegment("kept words", 0.0, 2.0, speaker=0),),
            archive=None,
        ),
    )
    row.state = state
    db_session.flush()
    return created, row


def test_an_open_session_is_recovered_from_the_browsers_backup(
    client, auth_headers, db_session, engine, backup
) -> None:
    created, row = _open_with_text(client, auth_headers, db_session, engine)

    response = _recover(client, auth_headers, created["session_uuid"])

    assert response.status_code == 200, response.text
    assert response.json()["state"] == "recovered"
    db_session.refresh(row)
    media = db_session.get(MediaFile, row.media_file_id)
    assert media.storage_path == backup.stored[0]
    assert media.storage_path.startswith(f"user_{media.user_id}/file_{media.id}/")
    assert media.content_type == "audio/wav"
    assert backup.dispatched == [str(media.uuid)]
    assert backup.discarded == [str(media.uuid)]
    assert backup.removed == []


def test_a_session_that_never_opened_has_nothing_to_recover(
    client, auth_headers, db_session, engine, backup
) -> None:
    created = _start(client, auth_headers).json()

    response = _recover(client, auth_headers, created["session_uuid"])

    assert response.status_code == 409
    assert backup.stored == [] and backup.dispatched == []


def test_a_strangers_session_is_a_404_on_recover(
    client, db_session, other_user_auth_headers, auth_headers, engine, backup
) -> None:
    created = _start(client, auth_headers).json()
    _only_session(db_session).state = "open"
    db_session.flush()

    response = _recover(client, other_user_auth_headers, created["session_uuid"])

    assert response.status_code == 404
    assert backup.stored == []


def test_a_file_that_is_not_audio_is_refused_before_it_is_stored(
    client, auth_headers, db_session, engine, backup
) -> None:
    created, row = _open_with_text(client, auth_headers, db_session, engine)

    response = _recover(client, auth_headers, created["session_uuid"], b"not audio at all", "x.wav")

    assert response.status_code == 400
    assert backup.stored == []
    db_session.refresh(row)
    assert row.state == "open"


def test_a_session_ended_by_someone_else_meanwhile_leaves_no_stored_backup(
    client, auth_headers, db_session, engine, backup
) -> None:
    created, row = _open_with_text(client, auth_headers, db_session, engine)

    def sweeper_wins() -> None:
        media = db_session.get(MediaFile, row.media_file_id)
        media.storage_path = "live/x/audio.wav"
        row.state = "abandoned"
        db_session.flush()

    backup.on_store = sweeper_wins

    response = _recover(client, auth_headers, created["session_uuid"])

    assert response.status_code == 409
    assert backup.removed == backup.stored
    assert backup.dispatched == []


def test_a_session_that_ended_with_no_audio_takes_the_backup_as_its_recording(
    client, auth_headers, db_session, engine, backup
) -> None:
    created, row = _open_with_text(client, auth_headers, db_session, engine, state="ended")
    assert db_session.get(MediaFile, row.media_file_id).storage_path == ""

    response = _recover(client, auth_headers, created["session_uuid"])

    assert response.status_code == 200, response.text
    db_session.refresh(row)
    media = db_session.get(MediaFile, row.media_file_id)
    assert (row.state, media.storage_path) == ("recovered", backup.stored[0])
    assert backup.dispatched == [str(media.uuid)]


@pytest.mark.parametrize("state", ["open", "ending", "ended"])
def test_a_held_file_is_not_recovered(
    client, auth_headers, db_session, engine, backup, monkeypatch, state
) -> None:
    """A recovery replaces the file's transcript and recording: a legal hold refuses it (plan 3.1)."""
    written: list[dict] = []
    monkeypatch.setattr(audit_logger, "log", lambda **kw: written.append(kw))
    created, row = _open_with_text(client, auth_headers, db_session, engine, state=state)
    media = db_session.get(MediaFile, row.media_file_id)
    media.legal_hold = True
    db_session.flush()

    response = _recover(client, auth_headers, created["session_uuid"])

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["error"] == "FILE_UNDER_LEGAL_HOLD"
    refused = [e for e in written if e["event_type"] is AuditEventType.CONTENT_HOLD_REFUSED]
    assert [(e["details"]["action"], e["resource_uuid"]) for e in refused] == [
        ("recover", str(media.uuid))
    ]
    assert backup.stored == [] and backup.dispatched == [] and backup.discarded == []
    db_session.refresh(row)
    assert row.state == state


@pytest.mark.parametrize("state", ["open", "ended"])
def test_a_file_taken_down_while_its_backup_uploads_is_tagged_and_not_transcribed(
    client, auth_headers, db_session, engine, backup, monkeypatch, state
) -> None:
    """D-046: the backup lands after the takedown tagged the file's objects, so it is settled
    against the takedown and the batch pass waits for the release."""
    from types import SimpleNamespace

    from app.core.enums import FileStatus
    from app.services.takedown import held_content

    settled: list[str | None] = []

    def _settle(snapshot: held_content.MediaSnapshot, read: object) -> SimpleNamespace:
        settled.append(snapshot.storage_path)
        return SimpleNamespace(complete=True)

    monkeypatch.setattr(held_content, "settle_file", _settle)
    created, row = _open_with_text(client, auth_headers, db_session, engine, state=state)

    def taken_down_meanwhile() -> None:
        media = db_session.get(MediaFile, row.media_file_id)
        media.pre_quarantine_status = FileStatus(media.status).value
        media.status = FileStatus.QUARANTINED
        media.is_quarantined = True
        db_session.flush()

    backup.on_store = taken_down_meanwhile

    response = _recover(client, auth_headers, created["session_uuid"])

    assert response.status_code == 200, response.text
    media = db_session.get(MediaFile, row.media_file_id)
    db_session.refresh(media)
    assert backup.dispatched == []
    assert settled == [backup.stored[0]]
    assert (media.status, media.pre_quarantine_status) == (FileStatus.QUARANTINED, "pending")


def test_a_file_under_takedown_is_not_recovered(
    client, auth_headers, db_session, engine, backup
) -> None:
    created, row = _open_with_text(client, auth_headers, db_session, engine, state="ended")
    media = db_session.get(MediaFile, row.media_file_id)
    media.is_quarantined = True
    db_session.flush()

    response = _recover(client, auth_headers, created["session_uuid"])

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["error"] == "file_under_takedown"
    assert backup.stored == [] and backup.dispatched == []


# --- an incomplete engine recording may be replaced by the backup (owner decision O-4) ------
# Pending wave run: these need Postgres (``scripts/test/run-backend-tests.sh --throwaway-db``).

INCOMPLETE = {"layout": "segments", "complete": False, "holes": [[0, 16000]]}


def _ended_with_engine_recording(client, auth_headers, db_session, engine, archive):
    from app.services.live.archive_keys import archive_key

    created, row = _open_with_text(client, auth_headers, db_session, engine, state="ended")
    media = db_session.get(MediaFile, row.media_file_id)
    media.storage_path = archive_key(str(media.uuid))
    media.file_size = 1234
    media.status = FileStatus.COMPLETED
    row.archive = archive
    row.end_reason = "client_stop"
    db_session.flush()
    return created, row, media


def test_an_incomplete_engine_recording_is_replaced_by_the_backup(
    client, auth_headers, db_session, engine, backup
) -> None:
    created, row, media = _ended_with_engine_recording(
        client, auth_headers, db_session, engine, INCOMPLETE
    )

    response = _recover(client, auth_headers, created["session_uuid"])

    assert response.status_code == 200, response.text
    db_session.refresh(row)
    db_session.refresh(media)
    assert (row.state, media.storage_path) == ("recovered", backup.stored[0])
    assert backup.dispatched == [str(media.uuid)]
    assert backup.discarded == [str(media.uuid)]


def test_a_complete_engine_recording_is_not_replaced(
    client, auth_headers, db_session, engine, backup
) -> None:
    created, row, media = _ended_with_engine_recording(
        client, auth_headers, db_session, engine, {"layout": "segments", "complete": True}
    )

    response = _recover(client, auth_headers, created["session_uuid"])

    assert response.status_code == 409
    assert backup.stored == [] and backup.dispatched == [] and backup.discarded == []


def test_a_recording_still_being_processed_is_not_replaced(
    client, auth_headers, db_session, engine, backup
) -> None:
    created, row, media = _ended_with_engine_recording(
        client, auth_headers, db_session, engine, INCOMPLETE
    )
    media.status = FileStatus.PROCESSING
    db_session.flush()

    response = _recover(client, auth_headers, created["session_uuid"])

    assert response.status_code == 409
    assert backup.stored == [] and backup.dispatched == []


def test_a_held_file_keeps_its_incomplete_recording(
    client, auth_headers, db_session, engine, backup, monkeypatch
) -> None:
    monkeypatch.setattr(audit_logger, "log", lambda **kw: None)
    created, row, media = _ended_with_engine_recording(
        client, auth_headers, db_session, engine, INCOMPLETE
    )
    media.legal_hold = True
    db_session.flush()
    before = media.storage_path

    response = _recover(client, auth_headers, created["session_uuid"])

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["error"] == "FILE_UNDER_LEGAL_HOLD"
    assert backup.stored == [] and backup.dispatched == [] and backup.discarded == []
    db_session.refresh(media)
    assert media.storage_path == before


def test_a_failed_dispatch_puts_the_engine_recording_back(
    client, auth_headers, db_session, engine, backup, monkeypatch
) -> None:
    from app.api.endpoints.live import live as live_endpoint
    from app.services.live import finalise

    created, row, media = _ended_with_engine_recording(
        client, auth_headers, db_session, engine, INCOMPLETE
    )
    before = (media.storage_path, media.file_size, row.end_reason)

    def broken(file_uuid: str) -> str:
        raise RuntimeError("broker down")

    monkeypatch.setattr(
        live_endpoint,
        "PORTS",
        finalise.Ports(live_endpoint.PORTS.save_draft, broken, live_endpoint.PORTS.assemble),
    )

    with pytest.raises(RuntimeError):
        _recover(client, auth_headers, created["session_uuid"])

    db_session.refresh(row)
    db_session.refresh(media)
    assert (media.storage_path, media.file_size, row.end_reason) == before
    assert row.state == "ended"


def test_the_file_page_is_told_when_the_recording_is_incomplete_and_replaceable(
    client, auth_headers, db_session, engine, backup
) -> None:
    from app.services.live import recording_state

    created, row, media = _ended_with_engine_recording(
        client, auth_headers, db_session, engine, INCOMPLETE
    )

    state = recording_state.describe(db_session, int(row.user_id), media)

    assert state is not None
    assert (state.incomplete, state.recoverable, state.assembly_failed) == (True, True, False)
    assert state.assembling is False
    assert state.missing_s == pytest.approx(1.0)
    assert str(state.session_uuid) == created["session_uuid"]
    # Only the owner is offered the backup.
    assert recording_state.describe(db_session, int(row.user_id) + 1, media) is None
