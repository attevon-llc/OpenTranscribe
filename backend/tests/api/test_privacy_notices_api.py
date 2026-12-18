"""``/privacy/notices`` and ``/admin/privacy-notices``: the consent notices over HTTP (#1132, L3).

Any signed-in user reads the notices in force; only a super_admin sets or clears an operator's own
text, each change is audited with the key, version and sha256 (never the text), a reused version
number is refused, and the unknown key is a 404.
"""

from __future__ import annotations

import pytest

from app.core import privacy_defaults as d
from app.services.privacy import notices

pytestmark = pytest.mark.usefixtures("db_session")

LIST = "/api/privacy/notices"
ADMIN = "/api/admin/privacy-notices"
KEY = d.NOTICE_UPLOAD_STATEMENT


@pytest.fixture
def audited(monkeypatch):
    seen: list[dict] = []
    from app.api.endpoints.privacy import privacy_consent

    monkeypatch.setattr(privacy_consent.audit_logger, "log", lambda **kwargs: seen.append(kwargs))
    return seen


def test_any_user_reads_every_notice_in_force_with_its_fingerprint(client, user_token_headers):
    response = client.get(LIST, headers=user_token_headers)

    assert response.status_code == 200
    body = {n["key"]: n for n in response.json()}
    assert set(body) == set(d.PRIVACY_NOTICE_KEYS)
    for key, notice in body.items():
        built_in = notices.built_in_notice(key)
        assert notice["version"] == built_in.version
        assert notice["sha256"] == built_in.sha256
        assert notice["source"] == "built_in"
        assert notice["markdown"] == built_in.markdown
        assert notice["locale"] == "en"


def test_the_list_needs_a_signed_in_user(client):
    assert client.get(LIST).status_code == 401


def test_a_super_admin_sets_and_clears_the_text_and_each_change_is_audited_without_the_text(
    client, super_admin_token_headers, user_token_headers, audited
):
    put = client.put(
        f"{ADMIN}/{KEY}",
        json={"version": "acme-1", "markdown": "Our counsel's wording."},
        headers=super_admin_token_headers,
    )

    assert put.status_code == 200
    assert (put.json()["version"], put.json()["source"]) == ("acme-1", "operator")
    served = {n["key"]: n for n in client.get(LIST, headers=user_token_headers).json()}
    assert served[KEY]["markdown"] == "Our counsel's wording."
    assert served[KEY]["sha256"] == put.json()["sha256"]

    gone = client.delete(f"{ADMIN}/{KEY}", headers=super_admin_token_headers)

    assert gone.status_code == 204
    back = {n["key"]: n for n in client.get(LIST, headers=user_token_headers).json()}
    assert back[KEY]["source"] == "built_in"
    events = [e for e in audited if e["event_type"].value == "privacy.notice.change"]
    assert [e["details"]["action"] for e in events] == ["set", "clear"]
    assert events[0]["details"]["sha256"] == put.json()["sha256"]
    assert "Our counsel's wording." not in repr(events)


def test_only_a_super_admin_may_change_a_notice(client, user_token_headers):
    body = {"version": "x-1", "markdown": "words"}

    assert client.put(f"{ADMIN}/{KEY}", json=body, headers=user_token_headers).status_code == 403
    assert client.delete(f"{ADMIN}/{KEY}", headers=user_token_headers).status_code == 403


def test_a_version_already_served_with_other_text_is_a_409(client, super_admin_token_headers):
    first = {"version": "acme-1", "markdown": "First words."}
    assert (
        client.put(f"{ADMIN}/{KEY}", json=first, headers=super_admin_token_headers).status_code
        == 200
    )

    clash = client.put(
        f"{ADMIN}/{KEY}",
        json={"version": "acme-1", "markdown": "Other words."},
        headers=super_admin_token_headers,
    )

    assert clash.status_code == 409
    assert clash.json()["detail"] == {"code": "version_exists"}


def test_an_unknown_notice_is_a_404_and_a_bad_body_a_422(client, super_admin_token_headers):
    body = {"version": "x-1", "markdown": "words"}

    assert (
        client.put(f"{ADMIN}/nope", json=body, headers=super_admin_token_headers).status_code == 404
    )
    assert client.delete(f"{ADMIN}/nope", headers=super_admin_token_headers).status_code == 404
    assert (
        client.put(
            f"{ADMIN}/{KEY}",
            json={"version": "", "markdown": "x"},
            headers=super_admin_token_headers,
        ).status_code
        == 422
    )
    assert (
        client.put(
            f"{ADMIN}/{KEY}",
            json={"version": "x-1", "markdown": "x", "extra": 1},
            headers=super_admin_token_headers,
        ).status_code
        == 422
    )
