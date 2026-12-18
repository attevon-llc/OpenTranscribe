"""Protected-media edge behaviour that no other test pins.

Covers the progress messages a user sees over the WebSocket, the handling of malformed upstream
bodies and token types, fresh field descriptors, and the exact log events of the registry
loader, the provider selector and the plain-http warning.
"""

from __future__ import annotations

import contextlib
import logging
import sys
import types
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from urllib.parse import urlparse

import pytest
import requests

from app.core.exceptions import InvalidInputError
from app.core.exceptions import UpstreamServiceError
from app.schemas.protected_media import AuthField
from app.schemas.protected_media import ProtectedMediaAuthConfig
from app.services.media_sources import protected_media_providers as pmp
from app.services.media_sources.protected_media_plugins import mediacms
from app.services.media_sources.protected_media_plugins.mediacms import MediacmsProvider
from app.services.media_sources.protected_media_types import MediaRequest

BASE = "https://m.example.com"
URL = f"{BASE}/view?m=vid1"
PKG_NAME = "app.services.media_sources.protected_media_plugins"
_INFO = {"title": "Talk", "original_media_url": "/media/original/v.mp4"}


@pytest.fixture(autouse=True)
def _no_env_sources(monkeypatch):
    monkeypatch.delenv("MEDIACMS_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("MEDIACMS_VERIFY_SSL", raising=False)


class _Wire:
    def __init__(self) -> None:
        self.pins: list[str] = []
        self.session = MagicMock()

    def pin(self, url: str, *, purpose: str) -> Any:
        self.pins.append(url)
        return SimpleNamespace(url=url, headers={"Host": urlparse(url).netloc})

    @contextlib.contextmanager
    def open(self, target: Any):
        yield self.session


def _provider(monkeypatch, hostname: str = "m.example.com") -> tuple[MediacmsProvider, _Wire]:
    provider = MediacmsProvider()
    row = {"hostname": hostname, "username": "u", "password": "p"}
    monkeypatch.setattr(provider, "_get_all_sources", lambda user_id=None: [row])
    wire = _Wire()
    monkeypatch.setattr(mediacms, "_pin_media_url", wire.pin)
    monkeypatch.setattr(mediacms, "pinned_requests_session", wire.open)
    return provider, wire


def _json(payload: Any) -> MagicMock:
    resp = MagicMock()
    resp.json.return_value = payload
    return resp


def _stream(chunks: list[bytes], length: str | None) -> MagicMock:
    resp = MagicMock()
    resp.headers = {} if length is None else {"Content-Length": length}
    resp.iter_content.return_value = chunks
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = False
    return resp


# ---------------------------------------------------------------- G-1 progress messages


def test_progress_messages_and_the_twenty_percent_report_precedes_the_download_pin(
    monkeypatch, tmp_path
):
    provider = MediacmsProvider()
    monkeypatch.setattr(provider, "_login_and_get_info", lambda *a, **k: ("vid1", BASE, _INFO, "t"))
    monkeypatch.setattr(provider, "_get_verify_ssl_for_host", lambda *a, **k: True)
    events: list[str] = []

    def _refuse(url, *, purpose):
        events.append("pin")
        raise InvalidInputError("refused")

    monkeypatch.setattr(mediacms, "_pin_media_url", _refuse)
    reports: list[tuple[int, str]] = []

    def _progress(pct: int, msg: str) -> None:
        events.append("progress")
        reports.append((pct, msg))

    with pytest.raises(InvalidInputError):
        provider.download(MediaRequest(URL, user_id=1), str(tmp_path), progress_callback=_progress)

    assert reports == [(20, "Starting authenticated media download...")]
    assert events == ["progress", "pin"]


def test_download_progress_messages(monkeypatch, tmp_path):
    provider = MediacmsProvider()
    monkeypatch.setattr(provider, "_login_and_get_info", lambda *a, **k: ("vid1", BASE, _INFO, "t"))
    monkeypatch.setattr(provider, "_get_verify_ssl_for_host", lambda *a, **k: True)
    wire = _Wire()
    monkeypatch.setattr(mediacms, "_pin_media_url", wire.pin)
    monkeypatch.setattr(mediacms, "pinned_requests_session", wire.open)
    wire.session.get.return_value = _stream([b"ab", b"cd"], "4")
    reports: list[tuple[int, str]] = []

    provider.download(
        MediaRequest(URL), str(tmp_path), progress_callback=lambda p, m: reports.append((p, m))
    )

    assert reports == [
        (20, "Starting authenticated media download..."),
        (40, "Downloading media..."),
        (60, "Downloading media..."),
    ]


# ---------------------------------------------------------------- G-2 / G-3 upstream bodies


def test_a_login_body_that_is_not_json_is_the_opaque_502(monkeypatch):
    provider, wire = _provider(monkeypatch)
    login = MagicMock()
    login.json.side_effect = requests.exceptions.JSONDecodeError("Expecting value", "<html>", 0)
    wire.session.post.return_value = login

    with pytest.raises(UpstreamServiceError) as exc:
        provider._login_and_get_info(MediaRequest(URL, user_id=1))

    assert exc.value.detail == "Could not fetch media information from the configured media source."
    assert isinstance(exc.value.__cause__, requests.exceptions.JSONDecodeError)


def test_an_info_body_that_is_not_json_is_the_opaque_502(monkeypatch):
    provider, wire = _provider(monkeypatch)
    wire.session.post.return_value = _json({"token": "auth"})
    info = MagicMock()
    info.json.side_effect = requests.exceptions.JSONDecodeError("Expecting value", "<html>", 0)
    wire.session.get.return_value = info

    with pytest.raises(UpstreamServiceError) as exc:
        provider._login_and_get_info(MediaRequest(URL, user_id=1))

    assert exc.value.detail == "Could not fetch media information from the configured media source."


def test_a_login_body_that_is_not_an_object_escapes_unwrapped(monkeypatch):
    provider, wire = _provider(monkeypatch)
    wire.session.post.return_value = _json(["not", "an", "object"])

    with pytest.raises(AttributeError):
        provider._login_and_get_info(MediaRequest(URL, user_id=1))


def test_a_non_string_auth_token_is_sent_and_returned_as_text(monkeypatch):
    provider, wire = _provider(monkeypatch)
    wire.session.post.return_value = _json({"token": 12345})
    wire.session.get.return_value = _json({"title": "T"})

    result = provider._login_and_get_info(MediaRequest(URL, user_id=1))

    assert result[3] == "12345"
    assert wire.session.get.call_args.kwargs["headers"]["authorization"] == "Token 12345"


# ---------------------------------------------------------------- G-4 non-string media url


def test_a_non_string_original_media_url_is_stringified_before_resolution(monkeypatch, tmp_path):
    provider = MediacmsProvider()
    info = {"title": "Talk", "original_media_url": 42}
    monkeypatch.setattr(provider, "_login_and_get_info", lambda *a, **k: ("vid1", BASE, info, "t"))
    monkeypatch.setattr(provider, "_get_verify_ssl_for_host", lambda *a, **k: True)
    wire = _Wire()
    monkeypatch.setattr(mediacms, "_pin_media_url", wire.pin)
    monkeypatch.setattr(mediacms, "pinned_requests_session", wire.open)
    wire.session.get.return_value = _stream([b"x"], None)

    provider.download(MediaRequest(URL), str(tmp_path))

    assert wire.pins == [f"{BASE}/42"]


# ---------------------------------------------------------------- G-5 fresh field dicts


def test_public_config_field_descriptors_are_fresh_per_call(monkeypatch):
    provider, _ = _provider(monkeypatch)

    first = provider.get_public_auth_config(user_id=1)
    assert first is not None
    first.fields[0].label = "tampered"
    first.fields.append(AuthField(name="extra", label="Extra", type="text"))
    second = provider.get_public_auth_config(user_id=1)

    assert second is not None
    assert second.fields == [
        AuthField(name="media_username", label="Media username", type="text"),
        AuthField(name="media_password", label="Media password", type="password"),
    ]
    assert second.auth_type == "user_password"


# ---------------------------------------------------------------- G-6 / G-7 registry


def _install_package(monkeypatch, tmp_path, files: dict[str, str]) -> None:
    pkg_dir = tmp_path / "fake_plugins"
    pkg_dir.mkdir()
    for name, content in files.items():
        (pkg_dir / f"{name}.py").write_text(content)
    fake_pkg = types.ModuleType(PKG_NAME)
    fake_pkg.__path__ = [str(pkg_dir)]
    monkeypatch.setitem(sys.modules, PKG_NAME, fake_pkg)
    import app.services as parent

    monkeypatch.setattr(parent, "protected_media_plugins", fake_pkg, raising=False)
    for mod_name in list(sys.modules):
        if mod_name.startswith(PKG_NAME + "."):
            monkeypatch.delitem(sys.modules, mod_name, raising=False)


def test_get_provider_returning_none_contributes_nothing(monkeypatch, tmp_path):
    _install_package(monkeypatch, tmp_path, {"nothing": "def get_provider():\n    return None\n"})

    assert pmp.discover_plugins() == []


def test_two_plugin_modules_load_in_iter_modules_order(monkeypatch, tmp_path):
    _install_package(
        monkeypatch,
        tmp_path,
        {
            "b_second": "class _P:\n    name = 'b'\nprovider = _P()\n",
            "a_first": "class _P:\n    name = 'a'\nprovider = _P()\n",
        },
    )

    assert [getattr(p, "name", None) for p in pmp.discover_plugins()] == ["a", "b"]


def test_a_signature_failure_is_skipped_inside_the_guarded_block(monkeypatch, caplog):
    import inspect

    good_form = ProtectedMediaAuthConfig(
        hosts=["a"], hosts_with_stored_credentials=[], auth_type="x", fields=[]
    )
    good = SimpleNamespace(get_public_auth_config=lambda: good_form)
    bad = SimpleNamespace(get_public_auth_config=lambda: None)
    real_signature = inspect.signature

    def _fail_for_bad(fn, *a, **k):
        if fn is bad.get_public_auth_config:
            raise ValueError("no signature found")
        return real_signature(fn, *a, **k)

    monkeypatch.setattr(inspect, "signature", _fail_for_bad)
    monkeypatch.setattr(pmp.registry, "providers", lambda: [bad, good])

    with caplog.at_level(logging.WARNING, logger=pmp.logger.name):
        configs = pmp.registry.auth_configs()

    assert configs == [good_form]
    assert any(
        "get_public_auth_config" in r.getMessage() and "SimpleNamespace" in r.getMessage()
        for r in caplog.records
    )


def test_load_warnings_name_the_plugin_module(monkeypatch, tmp_path, caplog):
    _install_package(
        monkeypatch,
        tmp_path,
        {
            "explodes_on_import": "raise RuntimeError('boom')\n",
            "explodes_in_factory": "def get_provider():\n    raise ValueError('nope')\n",
        },
    )

    with caplog.at_level(logging.WARNING, logger=pmp.logger.name):
        assert pmp.discover_plugins() == []

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any("explodes_on_import" in r.getMessage() for r in warnings)
    assert any("explodes_in_factory" in r.getMessage() for r in warnings)
    assert all(r.exc_info for r in warnings)


# ---------------------------------------------------------------- G-8 / G-9 login-leg lookups


def test_login_tls_lookup_receives_netloc_user_and_scheme(monkeypatch):
    provider, wire = _provider(monkeypatch, "https://m.example.com:8443")
    seen: list[tuple] = []

    def _verify(hostname, user_id=None, scheme=None):
        seen.append((hostname, user_id, scheme))
        return True

    monkeypatch.setattr(provider, "_get_verify_ssl_for_host", _verify)
    wire.session.post.return_value = _json({"token": "a"})
    wire.session.get.return_value = _json({})

    provider._login_and_get_info(MediaRequest("https://m.example.com:8443/view?m=v", user_id=7))

    assert seen == [("m.example.com:8443", 7, "https")]


def test_the_plain_http_warning_is_emitted_once_per_login_on_the_download_path(
    monkeypatch, tmp_path, caplog
):
    provider, wire = _provider(monkeypatch, "http://m.example.com:8080")
    wire.session.post.return_value = _json({"token": "a"})
    wire.session.get.side_effect = [_json(_INFO), _stream([b"x"], None)]

    with caplog.at_level(logging.WARNING, logger=mediacms.logger.name):
        provider.download(
            MediaRequest("http://m.example.com:8080/view?m=v", user_id=1), str(tmp_path)
        )

    hits = [
        r
        for r in caplog.records
        if "m.example.com:8080 is configured for plain http" in r.getMessage()
    ]
    assert len(hits) == 1
    assert hits[0].levelno == logging.WARNING


# ---------------------------------------------------------------- G-10 selector traceback


def test_a_raising_can_handle_is_logged_with_a_traceback(monkeypatch, caplog):
    class _Raising:
        def can_handle(self, request):
            raise RuntimeError("plugin bug")

    monkeypatch.setattr(pmp.registry, "providers", lambda: [_Raising()])

    with caplog.at_level(logging.WARNING, logger=pmp.logger.name):
        assert pmp.registry.provider_for(MediaRequest(URL, user_id=1)) is None

    records = [r for r in caplog.records if "_Raising" in r.getMessage()]
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].exc_info is not None
    assert URL in records[0].getMessage() and "plugin bug" in records[0].getMessage()
