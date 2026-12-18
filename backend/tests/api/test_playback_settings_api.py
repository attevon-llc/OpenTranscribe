"""The playback settings card: defaults, partial updates, validation and who may change them.

DEFECT THIS CATCHES: an admin setting that silently accepts a value the player cannot honour
(a height no encoder preset exists for), or that a plain user can change.
"""

from __future__ import annotations

import pytest

from app.services.playback import settings as playback_settings
from app.services.system import system_settings_service

pytestmark = pytest.mark.unit

_URL = "/api/admin/settings/playback"


def test_an_admin_reads_the_coded_defaults(client, admin_token_headers):
    response = client.get(_URL, headers=admin_token_headers)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "video_transcode": "auto",
        "max_height": 720,
        "video_encoder": "auto",
        "storage_mode": "on_demand",
    }


def test_a_partial_update_changes_only_what_it_names_and_persists(
    client, admin_token_headers, db_session
):
    first = client.put(_URL, json={"max_height": 480}, headers=admin_token_headers)
    second = client.put(_URL, json={"video_transcode": "off"}, headers=admin_token_headers)

    assert first.json() == {
        "video_transcode": "auto",
        "max_height": 480,
        "video_encoder": "auto",
        "storage_mode": "on_demand",
    }
    assert second.json() == {
        "video_transcode": "off",
        "max_height": 480,
        "video_encoder": "auto",
        "storage_mode": "on_demand",
    }
    stored = playback_settings.get_settings(db_session)
    assert (stored.video_transcode, stored.max_height) == ("off", 480)
    assert client.get(_URL, headers=admin_token_headers).json() == second.json()


@pytest.mark.parametrize(
    "body",
    [
        {"max_height": 360},
        {"max_height": "720p"},
        {"video_transcode": "always"},
        {"max_height": 0},
        {"video_encoder": "gpu"},
        {"storage_mode": "forever"},
    ],
)
def test_a_value_outside_the_allowed_set_is_a_422_and_changes_nothing(
    client, admin_token_headers, body
):
    response = client.put(_URL, json=body, headers=admin_token_headers)

    assert response.status_code == 422
    assert client.get(_URL, headers=admin_token_headers).json() == {
        "video_transcode": "auto",
        "max_height": 720,
        "video_encoder": "auto",
        "storage_mode": "on_demand",
    }


def test_a_plain_user_can_neither_read_nor_change_the_settings(client, user_token_headers):
    assert client.get(_URL, headers=user_token_headers).status_code == 403
    assert client.put(_URL, json={"max_height": 480}, headers=user_token_headers).status_code == 403


def test_an_unrecognised_stored_value_reads_as_the_default(db_session):
    # max_height before video_transcode, the order test_a_partial_update_... writes them in. A
    # test's rows stay locked until its transaction rolls back, so two workers writing the same
    # two keys in opposite orders deadlock (each waits on the other's uncommitted insert).
    system_settings_service.set_setting(db_session, playback_settings.KEY_MAX_HEIGHT, "999")
    system_settings_service.set_setting(db_session, playback_settings.KEY_VIDEO_TRANSCODE, "bogus")

    stored = playback_settings.get_settings(db_session)

    assert (stored.video_transcode, stored.max_height) == ("auto", 720)


def test_the_service_refuses_a_value_the_schema_would_have_refused(db_session):
    with pytest.raises(ValueError, match="max_height"):
        playback_settings.update_settings(db_session, max_height=360)
    with pytest.raises(ValueError, match="video_transcode"):
        playback_settings.update_settings(db_session, video_transcode="always")


def test_the_encoder_choice_persists_and_a_stored_junk_value_reads_as_auto(
    client, admin_token_headers, db_session
):
    saved = client.put(_URL, json={"video_encoder": "cpu"}, headers=admin_token_headers)
    assert saved.json()["video_encoder"] == "cpu"
    assert playback_settings.get_settings(db_session).video_encoder == "cpu"

    system_settings_service.set_setting(db_session, playback_settings.KEY_VIDEO_ENCODER, "nvidia")
    db_session.commit()
    assert playback_settings.get_settings(db_session).video_encoder == "auto"


def test_the_storage_mode_persists_and_a_stored_junk_value_reads_as_on_demand(
    client, admin_token_headers, db_session
):
    saved = client.put(_URL, json={"storage_mode": "pre_render"}, headers=admin_token_headers)
    assert saved.json()["storage_mode"] == "pre_render"
    assert playback_settings.get_settings(db_session).storage_mode == "pre_render"

    system_settings_service.set_setting(db_session, playback_settings.KEY_STORAGE_MODE, "forever")
    db_session.commit()
    assert playback_settings.get_settings(db_session).storage_mode == "on_demand"
    with pytest.raises(ValueError, match="storage_mode"):
        playback_settings.update_settings(db_session, storage_mode="forever")
