"""The live socket reaches the engine through every nginx the stack serves (issue #69).

Static, for the reason ``test_nginx_websocket_origin_headers.py`` is: the dynamic proof needs a
running prod or PKI stack. ``/engine/<engine id>/v1/live`` must exist in every shipped config,
reach the engine through a variable and Docker's resolver (the optional-upstream rule of
``frontend/CLAUDE.md``: nginx refuses to start on a literal host that does not resolve), upgrade
the connection, forward the browser's ``Origin`` (the engine checks it against its allow-list),
outlive the longest live session, and log with a format that never names the
``Sec-WebSocket-Protocol`` header, which carries the token.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]
LOCATION = re.compile(r"location\s+~\s+\^/engine/\(\?<eng>\[a-z0-9-\]\+\)/v1/live\$\s*\{")

#: Every shipped config that serves the app, and how many server blocks of it carry the socket.
CONFIGS = (
    ("frontend/nginx.conf", 1),
    ("frontend/nginx-pki.conf", 2),
    ("scripts/pki/nginx-pki-dev.conf", 1),
    ("nginx/site.conf.template", 1),
)
#: A live session ends at the user's recording limit, at most 8 h (``VALID_RECORDING_DURATIONS``).
LONGEST_SESSION_S = 8 * 3600


def _strip_comments(text: str) -> str:
    return "\n".join(line.split("#", 1)[0] if "#" in line else line for line in text.splitlines())


def _found(relative: str) -> list[str]:
    text = _strip_comments((REPO_ROOT / relative).read_text(encoding="utf-8"))
    bodies = []
    for match in LOCATION.finditer(text):
        depth, i = 1, match.end()
        while depth and i < len(text):
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            i += 1
        bodies.append(text[match.end() : i - 1])
    return bodies


def _bodies(relative: str) -> list[str]:
    """The live location bodies of a config; none is a failure, so no loop below can be empty."""
    bodies = _found(relative)
    assert bodies, f"{relative}: no live socket location"
    return bodies


@pytest.mark.parametrize(("relative", "expected"), CONFIGS)
def test_every_shipped_config_serves_the_live_socket(relative: str, expected: int):
    """Guard the guard: a parser that finds no block asserts nothing about it."""
    assert len(_found(relative)) == expected


#: One case per live location: a config with two server blocks (the PKI one) has two.
LOCATIONS = [(relative, i) for relative, count in CONFIGS for i in range(count)]


def _location(relative: str, index: int) -> str:
    return _bodies(relative)[index]


def _config(relative: str) -> str:
    return _strip_comments((REPO_ROOT / relative).read_text(encoding="utf-8"))


@pytest.mark.parametrize(("relative", "index"), LOCATIONS)
def test_the_upstream_is_a_variable_resolved_per_request(relative: str, index: int):
    assert re.search(r"\bresolver\s+127\.0\.0\.11\b", _config(relative)), "no Docker resolver"
    body = _location(relative, index)
    assert re.search(r"\bset\s+\$live_upstream\s+\$eng:8710\s*;", body), body
    # A literal host would stop nginx from starting when no engine is up.
    assert re.search(r"proxy_pass\s+http://\$live_upstream/v1/live\s*;", body), body


@pytest.mark.parametrize(("relative", "index"), LOCATIONS)
def test_the_connection_is_upgraded_and_the_origin_forwarded(relative: str, index: int):
    body = _location(relative, index)
    assert "proxy_http_version 1.1;" in body
    assert re.search(r"proxy_set_header\s+Upgrade\s+\$http_upgrade\s*;", body)
    assert re.search(r'proxy_set_header\s+Connection\s+"upgrade"\s*;', body)
    assert re.search(r"proxy_set_header\s+Origin\s+\$http_origin\s*;", body), (
        "the engine checks the browser's Origin against live.allowed_origins"
    )
    # An array directive: a location that sets any header inherits none from the server.
    assert re.search(r"proxy_set_header\s+X-Forwarded-For\s+\$remote_addr\s*;", body)
    assert re.search(r"proxy_set_header\s+X-Real-IP\s+\$remote_addr\s*;", body)


@pytest.mark.parametrize(("relative", "index"), LOCATIONS)
@pytest.mark.parametrize("directive", ["proxy_read_timeout", "proxy_send_timeout"])
def test_a_session_outlives_the_proxy_timeouts(relative: str, index: int, directive: str):
    body = _location(relative, index)
    match = re.search(rf"{directive}\s+(\d+)s\s*;", body)
    assert match, f"{relative}: no {directive}"
    assert int(match.group(1)) > LONGEST_SESSION_S
    assert re.search(r"proxy_buffering\s+off\s*;", body)


@pytest.mark.parametrize(("relative", "index"), LOCATIONS)
def test_the_access_log_never_names_the_token_header(relative: str, index: int):
    fmt = re.search(r"log_format\s+ot_live_ws\s+([^;]+);", _config(relative))
    assert fmt, f"{relative}: no ot_live_ws log_format"
    fields = set(re.findall(r"\$\w+", fmt.group(1)))
    assert "$http_sec_websocket_protocol" not in fields
    assert fields <= {
        "$remote_addr", "$time_local", "$request", "$status", "$body_bytes_sent",
        "$http_origin", "$http_user_agent",
    }  # fmt: skip
    assert re.search(r"access_log\s+\S+\s+ot_live_ws\s*;", _location(relative, index)), (
        "the socket is logged only with the token-free format"
    )


def test_the_vite_dev_server_proxies_the_socket():
    text = (REPO_ROOT / "frontend/vite.config.ts").read_text(encoding="utf-8")
    start = re.search(r"""['"]/engine['"]\s*:\s*\{""", text)
    assert start, "frontend/vite.config.ts: no '/engine' proxy entry"
    depth, i = 1, start.end()
    while depth and i < len(text):
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        i += 1
    body = text[start.end() : i - 1]
    assert re.search(r"\bws\s*:\s*true\b", body)
    assert re.search(r"\bchangeOrigin\s*:\s*false\b", body)
    assert not re.search(r"""\bOrigin['"]?\s*:""", body), "never rewrite the browser's Origin"
