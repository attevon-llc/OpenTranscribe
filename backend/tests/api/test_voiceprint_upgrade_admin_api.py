"""``/api/admin/voiceprint-upgrade`` and ``/api/voiceprint-upgrade/banner`` over HTTP.

Real Postgres (``scripts/test/run-backend-tests.sh --throwaway-db``). Role matrix (a user 403, an
admin reads, a super_admin operates), throttle bounds, idempotent transitions, the audit event
and the CSV export carrying no name or title. The v0.8.0 speaker-embedding cutover design notes.
"""

from __future__ import annotations

import contextlib
from typing import Any

import pytest
from sqlalchemy import text

from app.auth.audit_events import AuditEventType
from app.models.voiceprint_upgrade import SpeakerIdentityReview
from app.services.voiceprint_upgrade import repository as repo
from app.services.voiceprint_upgrade.vocab import LegacyKind
from tests.fixtures.speaker_cleanup_seams import make_file
from tests.fixtures.speaker_cleanup_seams import make_profile
from tests.fixtures.speaker_cleanup_seams import make_speaker

pytestmark = pytest.mark.xdist_group("voiceprint_upgrade_run")

BASE = "/api/admin/voiceprint-upgrade"
WRITES = [
    ("post", f"{BASE}/pause", None),
    ("post", f"{BASE}/resume", None),
    ("post", f"{BASE}/stop", None),
    ("put", f"{BASE}/throttle", {"pct": 40}),
    ("get", f"{BASE}/export.csv?kind=review", None),
]


@pytest.fixture
def run(db_session):
    created, was_created = repo.create_run_if_absent(db_session, LegacyKind.V4, "speakers_v4")
    assert was_created
    db_session.commit()
    return created


@pytest.fixture
def no_run_on_record(db_session) -> None:
    """An instance with no upgrade run, whatever runs a shared stack's other suites committed.

    Inside the test's own transaction (the routes read through ``db_session``), so the rollback
    restores them.
    """
    db_session.execute(text("DELETE FROM voiceprint_upgrade_run"))


@pytest.fixture
def dispatched(monkeypatch) -> list[dict]:
    sent: list[dict] = []
    monkeypatch.setattr(
        "app.core.celery.celery_app.send_task",
        lambda name, **kw: sent.append({"name": name, **kw}),
    )
    return sent


@pytest.fixture
def audited(monkeypatch) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "app.api.endpoints.voiceprint_upgrade.voiceprint_upgrade.audit_logger.log_admin_action",
        lambda **kw: seen.append(kw),
    )
    return seen


def _call(client, method: str, url: str, body, headers):
    kwargs: dict[str, Any] = {"headers": headers}
    if body is not None:
        kwargs["json"] = body
    return getattr(client, method)(url, **kwargs)


# --- role matrix -----------------------------------------------------------------------------


def test_a_user_cannot_read_the_run(client, run, user_token_headers):
    assert client.get(BASE, headers=user_token_headers).status_code == 403


def test_an_admin_reads_the_run_read_only(client, run, admin_token_headers):
    response = client.get(BASE, headers=admin_token_headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["state"] == "running" and body["legacy_kind"] == "v4"
    assert body["can_operate"] is False and body["available_actions"] == []
    assert [p["phase"] for p in body["phases"]] == [1, 2, 3]
    assert body["throttle_pct"] == 25


def test_a_super_admin_reads_the_run_with_its_controls(client, run, super_admin_token_headers):
    body = client.get(BASE, headers=super_admin_token_headers).json()
    assert body["can_operate"] is True and body["available_actions"] == ["pause", "stop"]


def test_no_run_reads_as_none(client, no_run_on_record, super_admin_token_headers):
    body = client.get(BASE, headers=super_admin_token_headers).json()
    assert body["state"] == "none" and body["percent"] == 0


@pytest.mark.parametrize(("method", "url", "body"), WRITES)
def test_only_a_super_admin_operates_the_run(
    client, run, dispatched, audited, user_token_headers, admin_token_headers, method, url, body
):
    for headers in (user_token_headers, admin_token_headers):
        assert _call(client, method, url, body, headers).status_code == 403
    assert audited == [] and dispatched == []


# --- operations ------------------------------------------------------------------------------


def test_pause_resume_and_stop_are_idempotent_and_audited(
    client, run, dispatched, audited, super_admin_token_headers, super_admin_user
):
    h = super_admin_token_headers
    assert client.post(f"{BASE}/pause", headers=h).json()["state"] == "paused"
    assert client.post(f"{BASE}/pause", headers=h).json()["state"] == "paused"
    resumed = client.post(f"{BASE}/resume", headers=h).json()
    assert resumed["state"] == "running"
    assert client.post(f"{BASE}/resume", headers=h).json()["state"] == "running"
    assert dispatched == [{"name": "voiceprint_upgrade.step", "args": [run.uuid]}], (
        "a second resume of a running run enqueues nothing"
    )
    stopped = client.post(f"{BASE}/stop", headers=h).json()
    assert stopped["state"] == "stopped" and stopped["available_actions"] == ["resume"]
    assert client.post(f"{BASE}/stop", headers=h).json()["state"] == "stopped"
    assert [a["details"] for a in audited] == [
        {"action": a} for a in ("pause", "pause", "resume", "resume", "stop", "stop")
    ]
    assert {a["event_type"] for a in audited} == {AuditEventType.ADMIN_VOICEPRINT_UPGRADE_CONTROL}
    assert {a["admin_user_id"] for a in audited} == {super_admin_user.id}


@pytest.mark.parametrize("pct", [4, 101, 0, -5])
def test_a_throttle_outside_5_to_100_is_422(client, run, audited, super_admin_token_headers, pct):
    response = client.put(f"{BASE}/throttle", json={"pct": pct}, headers=super_admin_token_headers)
    assert response.status_code == 422
    assert audited == []


@pytest.mark.parametrize("pct", [5, 60, 100])
def test_a_throttle_inside_the_bounds_is_stored(
    client, run, audited, super_admin_token_headers, pct
):
    response = client.put(f"{BASE}/throttle", json={"pct": pct}, headers=super_admin_token_headers)
    assert response.status_code == 200, response.text
    assert response.json()["throttle_pct"] == pct
    assert audited[-1]["details"] == {"action": "throttle", "pct": pct}


# --- CSV ---------------------------------------------------------------------------------------


@pytest.fixture
def page_sessions(monkeypatch, db_session):
    """The export reads each page in its own session; here that is the test's savepoint."""

    @contextlib.contextmanager
    def _scope():
        yield db_session

    monkeypatch.setattr("app.services.voiceprint_upgrade._db.session_scope", _scope)


def test_the_review_export_streams_uuids_and_no_names_or_titles(
    client, db_session, run, audited, page_sessions, normal_user, super_admin_token_headers
):
    media = make_file(db_session, normal_user)
    media.title = "Quarterly Secret Title"
    profile = make_profile(db_session, normal_user, "Zelda Secretname")
    speaker = make_speaker(
        db_session, normal_user, media, display_name="Zelda Secretname", profile_id=profile.id
    )
    db_session.add(
        SpeakerIdentityReview(
            run_id=run.id,
            speaker_id=speaker.id,
            media_file_id=media.id,
            owner_user_id=normal_user.id,
            reason="outlier",
            current_profile_id=profile.id,
            confidence=0.31,
        )
    )
    db_session.commit()
    # The route closes the request session before it streams: read the keys first.
    speaker_uuid, media_uuid, email = speaker.uuid, media.uuid, normal_user.email

    response = client.get(f"{BASE}/export.csv?kind=review", headers=super_admin_token_headers)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    lines = response.text.strip().splitlines()
    assert lines[0] == "speaker_uuid,file_uuid,status,reason,confidence,created_at"
    assert len(lines) == 2
    assert lines[1].startswith(f"{speaker_uuid},{media_uuid},open,outlier,0.31,")
    for secret in ("Zelda", "Secretname", "Quarterly", "Secret Title", email):
        assert secret not in response.text
    assert audited[-1]["details"] == {"action": "export", "kind": "review"}


def test_an_unknown_export_kind_is_422(client, run, super_admin_token_headers):
    response = client.get(f"{BASE}/export.csv?kind=names", headers=super_admin_token_headers)
    assert response.status_code == 422


# --- banner ----------------------------------------------------------------------------------


def test_the_banner_is_hidden_with_no_run(client, no_run_on_record, user_token_headers):
    body = client.get("/api/voiceprint-upgrade/banner", headers=user_token_headers).json()
    assert body == {"state": "none", "percent": 0, "my_open_reviews": 0, "show": False}


def test_the_banner_counts_only_the_callers_open_reviews(
    client, db_session, run, normal_user, other_user, user_token_headers
):
    for owner, n in ((normal_user, 2), (other_user, 1)):
        for _ in range(n):
            media = make_file(db_session, owner)
            speaker = make_speaker(db_session, owner, media)
            db_session.add(
                SpeakerIdentityReview(
                    run_id=run.id,
                    speaker_id=speaker.id,
                    media_file_id=media.id,
                    owner_user_id=owner.id,
                    reason="low_quality",
                )
            )
    db_session.commit()
    body = client.get("/api/voiceprint-upgrade/banner", headers=user_token_headers).json()
    assert body["state"] == "running" and body["show"] is True
    assert body["my_open_reviews"] == 2
