"""Shared ASR endpoint (SSRF) guard, extracted from Gladia (#883 lane A, #594).

Pure unit tests: DNS is monkeypatched at ``socket.getaddrinfo`` so nothing leaves the host.
"""

from __future__ import annotations

import socket

import pytest

from app.core.config import settings
from app.core.exceptions import ASRConfigurationError
from app.services.asr.endpoint_guard import resolve_guarded_base_url

_DEFAULT = "https://api.example-asr.test"


def _fake_dns(monkeypatch, mapping: dict[str, list[str]]) -> None:
    def fake(host, port, *args, **kwargs):
        if host not in mapping:
            raise socket.gaierror("no such host")
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port or 0)) for ip in mapping[host]
        ]

    monkeypatch.setattr(socket, "getaddrinfo", fake)


def _allow_private(monkeypatch, value: bool) -> None:
    monkeypatch.setattr(settings, "ASR_ALLOW_PRIVATE_ENDPOINTS", value, raising=False)


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:9000",
        "http://10.0.0.5",
        "http://192.168.1.2",
        "http://169.254.169.254",
        "http://localhost",
        "http://intranethost",  # dot-free name, resolves private (#820)
        "http://mixed.example.test",  # public AND private answers
    ],
)
def test_private_targets_refused_by_default(monkeypatch, url):
    _allow_private(monkeypatch, False)
    _fake_dns(
        monkeypatch,
        {
            "localhost": ["127.0.0.1"],
            "intranethost": ["10.1.2.3"],
            "mixed.example.test": ["93.184.216.34", "10.0.0.9"],
        },
    )
    with pytest.raises(ASRConfigurationError, match="not a permitted outbound target"):
        resolve_guarded_base_url(url, provider_label="Test", default=None)


def test_refusal_names_the_flag_and_label_but_not_the_url(monkeypatch):
    _allow_private(monkeypatch, False)
    with pytest.raises(ASRConfigurationError) as exc:
        resolve_guarded_base_url("http://10.9.8.7:1234", provider_label="Acme", default=None)
    msg = str(exc.value)
    assert "ASR_ALLOW_PRIVATE_ENDPOINTS" in msg
    assert "Acme" in msg
    assert "10.9.8.7" not in msg


def test_private_allowed_with_flag_but_metadata_still_refused(monkeypatch):
    _allow_private(monkeypatch, True)
    assert (
        resolve_guarded_base_url("http://192.168.1.2:8000/", provider_label="T", default=None)
        == "http://192.168.1.2:8000"
    )
    with pytest.raises(ASRConfigurationError):
        resolve_guarded_base_url("http://169.254.169.254", provider_label="T", default=None)


def test_public_host_allowed_and_trailing_slash_stripped(monkeypatch):
    _allow_private(monkeypatch, False)
    _fake_dns(monkeypatch, {"asr.public.test": ["93.184.216.34"]})
    assert (
        resolve_guarded_base_url("  https://asr.public.test/v1/ ", provider_label="T", default=None)
        == "https://asr.public.test/v1"
    )


def test_default_is_exempt_and_blank_falls_back_to_it(monkeypatch):
    _allow_private(monkeypatch, False)

    def boom(*a, **k):
        raise AssertionError("default must not trigger DNS")

    monkeypatch.setattr(socket, "getaddrinfo", boom)
    assert resolve_guarded_base_url("", provider_label="T", default=_DEFAULT) == _DEFAULT
    assert (
        resolve_guarded_base_url(_DEFAULT + "/", provider_label="T", default=_DEFAULT) == _DEFAULT
    )


@pytest.mark.parametrize("blank", ["", "   "])
def test_blank_without_default_is_a_config_error(blank):
    with pytest.raises(ASRConfigurationError):
        resolve_guarded_base_url(blank, provider_label="T", default=None)


@pytest.mark.parametrize("url", ["ftp://x.test", "http://", "not a url", "file:///etc/passwd"])
def test_malformed_or_non_http_refused(monkeypatch, url):
    _allow_private(monkeypatch, True)
    with pytest.raises(ASRConfigurationError):
        resolve_guarded_base_url(url, provider_label="T", default=None)


def test_default_is_not_exempt_when_no_default_given(monkeypatch):
    """default=None means every URL is checked, even one equal to a vendor's host."""
    _allow_private(monkeypatch, False)
    _fake_dns(monkeypatch, {"api.example-asr.test": ["10.0.0.1"]})
    with pytest.raises(ASRConfigurationError):
        resolve_guarded_base_url(_DEFAULT, provider_label="T", default=None)
