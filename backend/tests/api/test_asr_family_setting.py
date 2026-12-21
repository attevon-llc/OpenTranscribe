"""The ASR engine preference (``asr_family``: auto | parakeet | whisper), #366 P3.

A user setting on ``/user-settings/transcription``, an admin default on
``/admin/transcription-defaults``, the coded default ``whisper`` (one file model; ``auto`` and
``parakeet`` are opt-in), no environment variable. The
settings response also says whether the engine backend is active so the UI can explain why the
picker has no effect on the Python path.
"""

from __future__ import annotations

import pytest

from app.core.constants.asr import DEFAULT_ASR_FAMILY
from app.core.constants.asr import VALID_ASR_FAMILIES
from app.tasks.transcription.user_settings import _get_user_transcription_settings

USER_URL = "/api/user-settings/transcription"
DEFAULTS_URL = "/api/admin/transcription-defaults"


@pytest.fixture(autouse=True)
def _engine_state(monkeypatch):
    monkeypatch.setattr(
        "app.api.endpoints.accounts.user_settings_transcription.engine_backend_active",
        lambda: False,
    )


def test_the_coded_default_is_whisper_and_the_valid_values_are_the_three_options():
    assert DEFAULT_ASR_FAMILY == "whisper"
    assert VALID_ASR_FAMILIES == ("auto", "parakeet", "whisper")


def test_an_untouched_user_gets_whisper(client, user_token_headers, db_session, normal_user):
    body = client.get(USER_URL, headers=user_token_headers).json()
    assert body["asr_family"] == "whisper"
    assert _get_user_transcription_settings(db_session, normal_user.id)["asr_family"] == "whisper"


def test_a_choice_round_trips(client, user_token_headers):
    put = client.put(USER_URL, json={"asr_family": "parakeet"}, headers=user_token_headers)
    assert put.status_code == 200, put.text
    assert put.json()["asr_family"] == "parakeet"
    assert client.get(USER_URL, headers=user_token_headers).json()["asr_family"] == "parakeet"


def test_an_unknown_value_is_rejected(client, user_token_headers):
    response = client.put(USER_URL, json={"asr_family": "canary"}, headers=user_token_headers)
    assert response.status_code == 422


def test_the_response_says_whether_the_engine_backend_is_active(
    client, user_token_headers, monkeypatch
):
    assert client.get(USER_URL, headers=user_token_headers).json()["engine_backend_active"] is False
    monkeypatch.setattr(
        "app.api.endpoints.accounts.user_settings_transcription.engine_backend_active", lambda: True
    )
    assert client.get(USER_URL, headers=user_token_headers).json()["engine_backend_active"] is True


def test_the_admin_default_applies_until_the_user_chooses(
    client, admin_token_headers, user_token_headers, db_session, normal_user
):
    put = client.put(DEFAULTS_URL, json={"asr_family": "auto"}, headers=admin_token_headers)
    assert put.status_code == 200, put.text
    assert client.get(DEFAULTS_URL, headers=admin_token_headers).json()["asr_family"] == "auto"
    assert client.get(USER_URL, headers=user_token_headers).json()["asr_family"] == "auto"
    assert _get_user_transcription_settings(db_session, normal_user.id)["asr_family"] == "auto"

    client.put(USER_URL, json={"asr_family": "parakeet"}, headers=user_token_headers)
    assert client.get(USER_URL, headers=user_token_headers).json()["asr_family"] == "parakeet"
    assert _get_user_transcription_settings(db_session, normal_user.id)["asr_family"] == "parakeet"


def test_an_unknown_admin_default_is_rejected(client, admin_token_headers):
    response = client.put(DEFAULTS_URL, json={"asr_family": "canary"}, headers=admin_token_headers)
    assert response.status_code == 422


def test_the_engine_group_reset_returns_the_user_to_the_default(client, user_token_headers):
    client.put(USER_URL, json={"asr_family": "auto"}, headers=user_token_headers)
    reset = client.delete(f"{USER_URL}?group=engine", headers=user_token_headers)
    assert reset.status_code == 200
    assert client.get(USER_URL, headers=user_token_headers).json()["asr_family"] == "whisper"
