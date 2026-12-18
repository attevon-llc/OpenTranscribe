"""Characterization of every field branch of ``PUT /api/asr-settings/config/{uuid}``.

``update_asr_config`` applies each field of the partial update independently; these tests
pin the observable result of each one (name uniqueness, key replace/keep/encrypt-failure,
provider change side effects, region allowlist, active and shared toggles) so the handler
can be decomposed without changing behaviour.
"""

from __future__ import annotations

import pytest

from app.api.endpoints.asr import asr_settings as endpoint
from app.models.user_asr_settings import UserASRSettings

_ASR = "/api/asr-settings"


def _create(actor, name, **kw):
    body = {"name": name, "provider": "local", "model_name": "large-v3-turbo", **kw}
    resp = actor.post(_ASR, json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _put(actor, uuid, body):
    return actor.put(f"{_ASR}/config/{uuid}", json=body)


def _row(db_session, uuid) -> UserASRSettings:
    db_session.expire_all()
    row: UserASRSettings = (
        db_session.query(UserASRSettings).filter(UserASRSettings.uuid == uuid).one()
    )
    return row


def test_rename_to_another_configs_name_is_409_and_changes_nothing(as_owner):
    _create(as_owner, "Taken")
    other = _create(as_owner, "Mine")
    resp = _put(as_owner, other["uuid"], {"name": "Taken"})
    assert resp.status_code == 409
    assert resp.json()["detail"] == "Configuration named 'Taken' already exists"
    assert _row(as_owner.db, other["uuid"]).name == "Mine"


def test_renaming_a_config_to_its_own_name_succeeds(as_owner):
    cfg = _create(as_owner, "Same")
    resp = _put(as_owner, cfg["uuid"], {"name": "Same"})
    assert resp.status_code == 200
    assert resp.json()["name"] == "Same"


def test_new_api_key_is_stored_encrypted_and_resets_test_status(as_owner):
    cfg = _create(as_owner, "Keyed", provider="deepgram", model_name="nova-3", api_key="k1")
    row = _row(as_owner.db, cfg["uuid"])
    row.test_status = "success"
    as_owner.db.flush()
    old_blob = row.api_key
    resp = _put(as_owner, cfg["uuid"], {"api_key": "brand-new-key"})
    assert resp.status_code == 200
    assert resp.json()["has_api_key"] is True
    assert "brand-new-key" not in resp.text
    row = _row(as_owner.db, cfg["uuid"])
    assert row.api_key and row.api_key != old_blob and "brand-new-key" not in row.api_key
    assert row.test_status is None


@pytest.mark.parametrize("blank", ["", "   ", None])
def test_blank_or_null_api_key_keeps_the_stored_key(as_owner, blank):
    cfg = _create(as_owner, "Keep", provider="deepgram", model_name="nova-3", api_key="k1")
    row = _row(as_owner.db, cfg["uuid"])
    row.test_status = "success"
    as_owner.db.flush()
    before = row.api_key
    resp = _put(as_owner, cfg["uuid"], {"api_key": blank, "model_name": "nova-2"})
    assert resp.status_code == 200
    row = _row(as_owner.db, cfg["uuid"])
    assert row.api_key == before
    assert row.test_status == "success"
    assert row.model_name == "nova-2"


def test_api_key_with_broken_encryption_is_500_and_key_is_untouched(as_owner, monkeypatch):
    cfg = _create(as_owner, "Enc", provider="deepgram", model_name="nova-3", api_key="k1")
    before = _row(as_owner.db, cfg["uuid"]).api_key
    monkeypatch.setattr(endpoint, "test_encryption", lambda: False)
    resp = _put(as_owner, cfg["uuid"], {"api_key": "k2"})
    assert resp.status_code == 500
    assert resp.json()["detail"] == "Encryption system is not working properly"
    assert _row(as_owner.db, cfg["uuid"]).api_key == before


def test_api_key_that_fails_to_encrypt_is_500(as_owner, monkeypatch):
    cfg = _create(as_owner, "Enc2", provider="deepgram", model_name="nova-3", api_key="k1")
    monkeypatch.setattr(endpoint, "encrypt_api_key", lambda _v: "")
    resp = _put(as_owner, cfg["uuid"], {"api_key": "k2"})
    assert resp.status_code == 500
    assert resp.json()["detail"] == "Failed to encrypt API key"


def test_access_key_id_is_stored_encrypted_and_blank_keeps_it(as_owner):
    cfg = _create(
        as_owner,
        "Aws",
        provider="aws",
        model_name="standard",
        api_key="secret",
        access_key_id="AKIAOLD",
        region="us-east-1",
    )
    original = _row(as_owner.db, cfg["uuid"]).access_key_id
    assert _put(as_owner, cfg["uuid"], {"access_key_id": "  "}).status_code == 200
    assert _row(as_owner.db, cfg["uuid"]).access_key_id == original
    resp = _put(as_owner, cfg["uuid"], {"access_key_id": "AKIANEW"})
    assert resp.status_code == 200
    new = _row(as_owner.db, cfg["uuid"]).access_key_id
    assert new and new != original and "AKIANEW" not in new


def test_access_key_id_encryption_failures_are_500(as_owner, monkeypatch):
    cfg = _create(
        as_owner,
        "Aws2",
        provider="aws",
        model_name="standard",
        api_key="secret",
        access_key_id="AKIAOLD",
        region="us-east-1",
    )
    monkeypatch.setattr(endpoint, "test_encryption", lambda: False)
    resp = _put(as_owner, cfg["uuid"], {"access_key_id": "AKIANEW"})
    assert (resp.status_code, resp.json()["detail"]) == (
        500,
        "Encryption system is not working properly",
    )
    monkeypatch.setattr(endpoint, "test_encryption", lambda: True)
    monkeypatch.setattr(endpoint, "encrypt_api_key", lambda _v: None)
    resp = _put(as_owner, cfg["uuid"], {"access_key_id": "AKIANEW"})
    assert (resp.status_code, resp.json()["detail"]) == (500, "Failed to encrypt access key ID")


def test_region_is_validated_against_the_existing_provider_and_stored(as_owner):
    cfg = _create(
        as_owner,
        "Reg",
        provider="aws",
        model_name="standard",
        api_key="secret",
        access_key_id="AKIAOLD",
        region="us-east-1",
    )
    bad = _put(as_owner, cfg["uuid"], {"region": "mars-west-1"})
    assert bad.status_code == 400
    assert bad.json()["detail"] == "Unknown AWS region 'mars-west-1'"
    assert _row(as_owner.db, cfg["uuid"]).region == "us-east-1"
    assert _put(as_owner, cfg["uuid"], {"region": "eu-west-1"}).status_code == 200
    assert _row(as_owner.db, cfg["uuid"]).region == "eu-west-1"


def test_base_url_and_model_name_are_updated(as_owner):
    cfg = _create(as_owner, "Url")
    resp = _put(
        as_owner,
        cfg["uuid"],
        {"base_url": "https://asr.example.com", "model_name": "parakeet-tdt-0.6b-v3"},
    )
    assert resp.status_code == 200
    row = _row(as_owner.db, cfg["uuid"])
    assert (row.base_url, row.model_name) == ("https://asr.example.com", "parakeet-tdt-0.6b-v3")


def test_a_local_config_cannot_be_moved_to_a_model_the_engine_does_not_serve(
    as_owner, unserved_model
):
    cfg = _create(as_owner, "Unserved")
    resp = _put(as_owner, cfg["uuid"], {"model_name": unserved_model})
    assert resp.status_code == 400
    assert resp.json()["detail"]["code"] == "local_model_not_served"
    assert _row(as_owner.db, cfg["uuid"]).model_name == "large-v3-turbo"


def test_same_provider_keeps_the_key_and_a_changed_provider_clears_it_and_test_status(as_owner):
    cfg = _create(as_owner, "Prov", provider="deepgram", model_name="nova-3", api_key="k1")
    row = _row(as_owner.db, cfg["uuid"])
    row.test_status, row.test_message = "success", "ok"
    as_owner.db.flush()
    key = row.api_key
    assert (
        _put(
            as_owner,
            cfg["uuid"],
            {"provider": "deepgram", "model_name": "nova-3"},
        ).status_code
        == 200
    )
    row = _row(as_owner.db, cfg["uuid"])
    assert (row.api_key, row.test_status, row.test_message) == (key, None, None)
    _put(
        as_owner,
        cfg["uuid"],
        {"provider": "assemblyai", "model_name": "universal"},
    )
    row = _row(as_owner.db, cfg["uuid"])
    assert (row.api_key, row.provider) == (None, "assemblyai")


def test_is_active_toggle_off_on_a_non_active_config_is_stored(as_owner):
    _create(as_owner, "First")  # auto-activates
    second = _create(as_owner, "Second")
    resp = _put(as_owner, second["uuid"], {"is_active": False})
    assert resp.status_code == 200
    assert _row(as_owner.db, second["uuid"]).is_active is False
    assert _put(as_owner, second["uuid"], {"is_active": True}).status_code == 200
    assert _row(as_owner.db, second["uuid"]).is_active is True
