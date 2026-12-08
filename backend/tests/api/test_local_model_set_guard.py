"""``POST /asr-settings/local-model/set`` accepts only catalog models the engine serves (#1246).

Before: any string containing ``/`` was accepted, every discovery short name (``distil-*``) was
accepted, and the model was never checked to be served. Now the id must be a catalog id (or an
alias of one) and the engine must serve it now (its set installed and loaded); a model it does
not serve, including one installed since it started, is a 409 ``local_model_not_installed``.
"""

from __future__ import annotations

import pytest
from fixtures.engine_served import serve

from app.models.system_settings import SystemSettings

SET = "/api/asr-settings/local-model/set"
LARGE_V3 = "large-v3"
CRISPER = "nyrahealth/faster_CrisperWhisper"


@pytest.fixture(autouse=True)
def _full_deployment(pipeline_env):
    """Pin a full (non-lite) deployment so the lite refusal cannot mask the guard."""
    pipeline_env("full")


def _stored(db_session) -> str | None:
    db_session.expire_all()
    row = db_session.query(SystemSettings).filter(SystemSettings.key == "asr.local_model").first()
    return None if row is None else str(row.value)


def _post(client, headers, name):
    return client.post(SET, json={"model_name": name}, headers=headers)


@pytest.mark.parametrize(
    "name",
    ["someone/else-ct2", "Systran/faster-whisper-large-v3", "large-v4"],
)
def test_a_non_catalog_name_is_refused_with_a_code(
    client, super_admin_token_headers, db_session, engine_serves, name
):
    serve(engine_serves, LARGE_V3)

    response = _post(client, super_admin_token_headers, name)

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == {
        "code": "unknown_local_model",
        "message": "This model is not in the list of supported local models.",
    }
    assert _stored(db_session) is None


def test_a_catalog_model_the_engine_does_not_serve_is_refused(
    client, super_admin_token_headers, db_session, engine_serves
):
    response = _post(client, super_admin_token_headers, "large-v3")

    assert response.status_code == 409, response.text
    assert response.json()["detail"] == {
        "code": "local_model_not_installed",
        "message": "Install this model before choosing it.",
    }
    assert _stored(db_session) is None


def test_a_served_catalog_model_is_stored(
    client, super_admin_token_headers, db_session, engine_serves
):
    serve(engine_serves, LARGE_V3)

    response = _post(client, super_admin_token_headers, "large-v3")

    assert response.status_code == 200, response.text
    assert response.json()["model_name"] == "large-v3"
    assert _stored(db_session) == "large-v3"


def test_faster_whispers_short_name_is_stored_as_its_catalog_id(
    client, super_admin_token_headers, db_session, engine_serves
):
    serve(engine_serves, LARGE_V3)

    response = _post(client, super_admin_token_headers, "large")

    assert response.status_code == 200, response.text
    assert response.json()["model_name"] == "large-v3"
    assert _stored(db_session) == "large-v3"


@pytest.mark.usefixtures("unserved_model")
def test_a_model_no_engine_runtime_serves_is_refused_even_when_loaded(
    client, super_admin_token_headers, db_session, engine_serves
):
    serve(engine_serves, "large-v1")

    response = _post(client, super_admin_token_headers, "large-v1")

    assert response.status_code == 400, response.text
    assert response.json()["detail"]["code"] == "local_model_not_served"
    assert _stored(db_session) is None


@pytest.mark.parametrize(
    "alias", ["crisperwhisper", "faster_crisperwhisper", "nyrahealth/CrisperWhisper"]
)
def test_crisperwhisper_waits_for_its_licence_to_be_accepted_even_when_served(
    client, super_admin_token_headers, db_session, engine_serves, alias
):
    engine_serves.add("whisper-crisperwhisper")

    response = _post(client, super_admin_token_headers, alias)

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "licence_not_accepted"
    assert _stored(db_session) is None


def test_an_alias_of_a_model_the_engine_does_not_serve_is_refused(
    client, super_admin_token_headers, engine_serves
):
    response = _post(client, super_admin_token_headers, "large")

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "local_model_not_installed"


def test_a_plain_admin_is_refused(client, admin_token_headers, engine_serves):
    serve(engine_serves, LARGE_V3)

    assert _post(client, admin_token_headers, "large-v3").status_code == 403


def test_on_lite_the_lite_refusal_wins_over_the_guard(
    client, super_admin_token_headers, engine_serves, pipeline_env
):
    pipeline_env("lite")

    response = _post(client, super_admin_token_headers, "large-v3")

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "local_asr_unavailable"
