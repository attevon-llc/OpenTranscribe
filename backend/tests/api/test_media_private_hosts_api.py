"""The private media host allowlist: super-admin only, default-deny, never lifts the metadata block.

The policy is enforced at every entry point that stores or dials a media source address:
``POST`` and ``PUT /api/user-settings/media-sources`` (``assert_source_address_reachable``)
and every MediaCMS request (``pin_media_url``). Each has a refused-by-default and an
allowed-once-listed test here.
"""

from __future__ import annotations

import uuid

import pytest

from app.auth.audit_events import AuditEventType
from app.core.exceptions import InvalidInputError
from app.core.exceptions import UnprocessableInputError
from app.models.user_media_source import UserMediaSource
from app.services.media_sources import media_private_hosts

URL = "/api/admin/media-private-hosts"
USER_PATH = "/api/user-settings/media-sources"


class _Borrowed:
    """The test session, lent to code that opens its own ``SessionLocal()`` and closes it."""

    def __init__(self, session):
        self._session = session

    def __getattr__(self, name):
        return getattr(self._session, name)

    def close(self):
        """Closing is the test's job, not the borrower's."""


@pytest.fixture(autouse=True)
def _shared_session(monkeypatch, db_session):
    monkeypatch.setattr("app.db.base.SessionLocal", lambda: _Borrowed(db_session))


@pytest.fixture
def private_dns(monkeypatch):
    """Resolve the test names to private / metadata addresses without real DNS."""
    import socket

    table = {
        "media.lan": "10.0.0.5",
        "metadata.example": "169.254.169.254",
        "public.example": "93.184.216.34",
    }

    def fake(host, port, *args, **kwargs):
        if host in table:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (table[host], port or 0))]
        raise socket.gaierror(host)

    monkeypatch.setattr(socket, "getaddrinfo", fake)


def _create(db_session, hostname: str) -> None:
    media_private_hosts.assert_source_address_reachable(db_session, hostname)


def test_private_host_is_refused_by_default_with_an_actionable_message(private_dns, db_session):
    with pytest.raises(UnprocessableInputError, match="media_source_private_host"):
        _create(db_session, "http://media.lan")


def test_private_host_is_accepted_once_a_super_admin_lists_it(
    private_dns, db_session, super_admin_token_headers, client
):
    resp = client.put(URL, json={"hosts": ["http://media.lan"]}, headers=super_admin_token_headers)
    assert resp.status_code == 200
    assert resp.json()["hosts"] == ["http://media.lan"]
    _create(db_session, "http://media.lan")
    # A different scheme or port is a different origin.
    with pytest.raises(UnprocessableInputError, match="media_source_private_host"):
        _create(db_session, "https://media.lan")
    with pytest.raises(UnprocessableInputError, match="media_source_private_host"):
        _create(db_session, "http://media.lan:8080")


def test_listing_a_host_never_unblocks_cloud_metadata(private_dns, db_session):
    media_private_hosts.set_private_hosts(db_session, ["http://metadata.example"])
    with pytest.raises(UnprocessableInputError, match="media_source_private_host"):
        _create(db_session, "http://metadata.example")


def test_the_message_does_not_reveal_whether_the_name_resolves(private_dns, db_session):
    with pytest.raises(UnprocessableInputError) as private:
        _create(db_session, "http://media.lan")
    with pytest.raises(UnprocessableInputError) as unresolvable:
        _create(db_session, "http://nothing-here.example")
    assert private.value.detail == unresolvable.value.detail


def test_only_a_super_admin_can_change_the_list(client, admin_token_headers, user_token_headers):
    assert (
        client.put(URL, json={"hosts": ["a.lan"]}, headers=admin_token_headers).status_code == 403
    )
    assert client.get(URL, headers=user_token_headers).status_code == 403


def test_put_is_audited_and_malformed_entries_are_rejected(
    client, super_admin_token_headers, monkeypatch
):
    events = []
    monkeypatch.setattr(
        "app.api.endpoints.media_sources.media_private_hosts.audit_logger.log",
        lambda **kw: events.append(kw),
    )
    ok = client.put(URL, json={"hosts": ["media.lan"]}, headers=super_admin_token_headers)
    assert ok.status_code == 200
    assert [e["event_type"] for e in events] == [AuditEventType.ADMIN_SETTINGS_CHANGE]
    bad = client.put(URL, json={"hosts": ["ftp://x.lan"]}, headers=super_admin_token_headers)
    assert bad.status_code == 422
    # A fixed sentence, never the validator's exception text (issue #859).
    assert bad.json()["detail"] == (
        "Each private host must be an http:// or https:// address or a bare hostname, "
        "with an optional port"
    )


def test_the_fetch_path_honours_the_same_list(private_dns, db_session):
    """Adding a host is not enough: the pinned fetch must also be allowed to dial it."""
    login = "http://media.lan/api/v1/login"
    with pytest.raises(InvalidInputError):
        media_private_hosts.pin_media_url(login, purpose="test")
    media_private_hosts.set_private_hosts(db_session, ["http://media.lan"])
    assert media_private_hosts.pin_media_url(login, purpose="test").address == "10.0.0.5"
    media_private_hosts.set_private_hosts(db_session, ["http://metadata.example"])
    with pytest.raises(InvalidInputError):
        media_private_hosts.pin_media_url("http://metadata.example/latest", purpose="test")


def test_creating_a_source_on_a_private_host_follows_the_list(
    private_dns, db_session, client, user_token_headers
):
    """``POST``: the schema checks shape only, so the endpoint must enforce the policy."""
    refused = client.post(
        USER_PATH, json={"hostname": "http://media.lan"}, headers=user_token_headers
    )
    assert refused.status_code == 422
    assert "media_source_private_host" in refused.json()["detail"]

    media_private_hosts.set_private_hosts(db_session, ["http://media.lan"])
    allowed = client.post(
        USER_PATH, json={"hostname": "http://media.lan"}, headers=user_token_headers
    )
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["hostname"] == "http://media.lan"


def test_moving_a_source_to_a_private_host_follows_the_list(
    private_dns, db_session, client, normal_user, user_token_headers
):
    """``PUT``: changing a public source's hostname to a private one is the same decision."""
    row = UserMediaSource(
        uuid=uuid.uuid4(),
        user_id=normal_user.id,
        hostname="http://public.example",
        provider_type="mediacms",
        verify_ssl=True,
        is_active=True,
        is_shared=False,
    )
    db_session.add(row)
    db_session.commit()
    path = f"{USER_PATH}/{row.uuid}"

    refused = client.put(path, json={"hostname": "http://media.lan"}, headers=user_token_headers)
    assert refused.status_code == 422
    assert "media_source_private_host" in refused.json()["detail"]
    db_session.refresh(row)
    assert row.hostname == "http://public.example"

    media_private_hosts.set_private_hosts(db_session, ["http://media.lan"])
    allowed = client.put(path, json={"hostname": "http://media.lan"}, headers=user_token_headers)
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["hostname"] == "http://media.lan"
