"""Disable / Enable an AI connection (plan section 9.3, v495 ``user_llm_settings.is_enabled``).

``is_active`` is the exclusive DEFAULT mirror; ``is_enabled`` is the on/off switch. These drive
the real routes against the live DB with no provider call. The rules under test:

* disabling is a plain update that does not reset the connection's test status;
* a disabled connection cannot be made the default (409, a fixed body: the safer choice, because
  enabling it as a side effect of a click on "Set as default" would send transcripts to a
  provider the user had switched off);
* the connection that IS the default cannot be disabled (409): nothing would then answer an
  untasked call, and falling back to the deployment's provider would be a silent move;
* deleting the default promotes only an enabled connection.
"""

from __future__ import annotations

from typing import Any

from fastapi import status

_BASE = "/api/llm-settings"


def _payload(name: str, **over: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "name": name,
        "provider": "openai",
        "model_name": "gpt-4o-mini",
        "api_key": "sk-fixture-key-123",  # gitleaks:allow - fake fixture key
        "base_url": "https://api.openai.com/v1",
        "max_tokens": 8192,
        "temperature": "0.3",
    }
    payload.update(over)
    return payload


def _create(client, headers, name: str) -> dict[str, Any]:
    resp = client.post(_BASE, json=_payload(name), headers=headers)
    assert resp.status_code == status.HTTP_200_OK, resp.text
    created: dict[str, Any] = resp.json()
    return created


def _two(client, headers) -> tuple[dict[str, Any], dict[str, Any]]:
    """The first connection becomes the default; the second is not."""
    first = _create(client, headers, "Default One")
    second = _create(client, headers, "Other Two")
    assert first["is_active"] is True and second["is_active"] is False
    return first, second


def _put(client, headers, uuid: str, **body: object):
    return client.put(f"{_BASE}/config/{uuid}", json=body, headers=headers)


def test_a_new_connection_is_enabled(client, user_token_headers):
    created = _create(client, user_token_headers, "Fresh")
    assert created["is_enabled"] is True


def test_disabling_and_enabling_round_trips_and_keeps_the_test_status(client, user_token_headers):
    _, other = _two(client, user_token_headers)

    off = _put(client, user_token_headers, other["uuid"], is_enabled=False)
    assert off.status_code == status.HTTP_200_OK, off.text
    assert off.json()["is_enabled"] is False
    assert off.json()["test_status"] == other["test_status"], "a switch is not a settings change"

    listed = client.get(_BASE, headers=user_token_headers).json()["configurations"]
    assert {c["name"]: c["is_enabled"] for c in listed} == {
        "Default One": True,
        "Other Two": False,
    }

    on = _put(client, user_token_headers, other["uuid"], is_enabled=True)
    assert on.json()["is_enabled"] is True


def test_the_default_connection_cannot_be_disabled(client, user_token_headers):
    default, _ = _two(client, user_token_headers)

    refused = _put(client, user_token_headers, default["uuid"], is_enabled=False)

    assert refused.status_code == status.HTTP_409_CONFLICT
    assert refused.json()["detail"]["code"] == "llm_default_connection_cannot_be_disabled"
    again = client.get(f"{_BASE}/config/{default['uuid']}", headers=user_token_headers).json()
    assert again["is_enabled"] is True


def test_a_disabled_connection_cannot_be_made_the_default_by_set_active(client, user_token_headers):
    _, other = _two(client, user_token_headers)
    _put(client, user_token_headers, other["uuid"], is_enabled=False)

    refused = client.post(
        f"{_BASE}/set-active",
        json={"configuration_id": other["uuid"]},
        headers=user_token_headers,
    )

    assert refused.status_code == status.HTTP_409_CONFLICT
    assert refused.json()["detail"]["code"] == "llm_connection_disabled"
    listed = client.get(_BASE, headers=user_token_headers).json()
    assert listed["active_configuration_id"] != other["uuid"]


def test_a_disabled_connection_cannot_be_made_the_default_by_an_update(client, user_token_headers):
    _, other = _two(client, user_token_headers)
    _put(client, user_token_headers, other["uuid"], is_enabled=False)

    refused = _put(client, user_token_headers, other["uuid"], is_active=True)

    assert refused.status_code == status.HTTP_409_CONFLICT
    assert refused.json()["detail"]["code"] == "llm_connection_disabled"


def test_disabling_and_defaulting_in_one_request_is_refused(client, user_token_headers):
    _, other = _two(client, user_token_headers)

    refused = _put(client, user_token_headers, other["uuid"], is_enabled=False, is_active=True)

    assert refused.status_code == status.HTTP_409_CONFLICT
    again = client.get(f"{_BASE}/config/{other['uuid']}", headers=user_token_headers).json()
    assert again["is_enabled"] is True, "the refused request changed nothing"


def test_an_enabled_connection_can_become_the_default_again(client, user_token_headers):
    default, other = _two(client, user_token_headers)
    _put(client, user_token_headers, other["uuid"], is_enabled=False)
    _put(client, user_token_headers, other["uuid"], is_enabled=True)

    done = client.post(
        f"{_BASE}/set-active",
        json={"configuration_id": other["uuid"]},
        headers=user_token_headers,
    )

    assert done.status_code == status.HTTP_200_OK, done.text
    assert done.json()["is_active"] is True
    assert default["uuid"] != other["uuid"]


def test_deleting_the_default_promotes_an_enabled_connection_only(client, user_token_headers):
    default, off = _two(client, user_token_headers)
    on = _create(client, user_token_headers, "Third On")
    _put(client, user_token_headers, off["uuid"], is_enabled=False)

    deleted = client.delete(f"{_BASE}/config/{default['uuid']}", headers=user_token_headers)
    assert deleted.status_code == status.HTTP_200_OK, deleted.text

    listed = client.get(_BASE, headers=user_token_headers).json()
    assert listed["active_configuration_id"] == on["uuid"]


def test_deleting_the_default_with_only_disabled_ones_left_leaves_no_default(
    client, user_token_headers
):
    default, off = _two(client, user_token_headers)
    _put(client, user_token_headers, off["uuid"], is_enabled=False)

    client.delete(f"{_BASE}/config/{default['uuid']}", headers=user_token_headers)

    listed = client.get(_BASE, headers=user_token_headers).json()
    assert listed["active_configuration_id"] is None
