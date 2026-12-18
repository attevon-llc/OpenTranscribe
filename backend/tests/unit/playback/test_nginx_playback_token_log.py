"""nginx never writes the HLS playback token to its access log.

``/api/files/{uuid}/hls/{token}/...`` carries a bearer credential as a path segment
(``services/playback/tokens.py``), and nginx's default ``combined`` format logs the request line
and the referrer verbatim. Every shipped config therefore logs through ``ot_api``, whose request
and referrer come from ``map`` blocks that replace that segment with the placeholder the
backend's ``uvicorn.access`` filter writes (``core/logging_config.REDACTED_PATH_SEGMENT``).

Static, like ``test_nginx_live_route.py``: the dynamic proof needs a running prod or PKI stack.
The map's regex is exercised here by translating it to Python (PCRE named groups ``(?<n>`` are
``(?P<n>`` in ``re``; nginx substitutes ``${n}`` in the value, ngx_http_map_module).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.core.logging_config import REDACTED_PATH_SEGMENT
from app.services.playback import tokens

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
CONFIGS = (
    "frontend/nginx.conf",
    "frontend/nginx-pki.conf",
    "scripts/ops/pki/nginx-pki-dev.conf",
    "nginx/site.conf.template",
)
#: Formats an access_log may name: the token-free API format and the live socket's own.
ALLOWED_FORMATS = {"ot_api", "ot_live_ws"}

_FILE = "3f1c2a4e-9b7d-4c1e-8a2f-5d6e7f809a1b"


def _minted_token() -> str:
    """A token exactly as the backend mints it, so the test sees the real URL segment."""
    return tokens.issue(
        tokens.PlaybackToken(
            file_uuid=_FILE,
            user_id=7,
            owner_id=7,
            org_id=None,
            session_id="9d6f2b0e-0000-4000-8000-000000000001",
            route="hls_video",
            audio_stream_index=None,
            max_height=720,
            expires_at=1_800_000_000,
            segment_count=100,
        )
    )


_TOKEN = _minted_token()


def _config(relative: str) -> str:
    text = (REPO_ROOT / relative).read_text(encoding="utf-8")
    return "\n".join(line.split("#", 1)[0] for line in text.splitlines())


def _blocks(text: str, opener: str) -> list[str]:
    """Bodies of every ``<opener> ... {`` block, braces matched."""
    bodies = []
    for match in re.finditer(opener + r"[^{;]*\{", text):
        depth, i = 1, match.end()
        while depth and i < len(text):
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            i += 1
        bodies.append(text[match.end() : i - 1])
    return bodies


def _top_level(body: str) -> str:
    """``body`` with every nested ``{...}`` block removed: the block's own directives."""
    out, depth = [], 0
    for ch in body:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif depth == 0:
            out.append(ch)
    return "".join(out)


def _map(text: str, source: str, target: str) -> tuple[re.Pattern[str], str]:
    """The regex entry of ``map <source> <target>`` as a Python pattern, and its value."""
    bodies = _blocks(text, rf"map\s+{re.escape(source)}\s+{re.escape(target)}\s*")
    assert len(bodies) == 1, f"one map {source} {target} expected, found {len(bodies)}"
    entry = re.search(r'"~([^"]+)"\s+"([^"]+)"\s*;', bodies[0])
    assert entry, f"map {source} {target}: no regex entry"
    assert re.search(rf"default\s+{re.escape(source)}\s*;", bodies[0]), "default keeps the value"
    return re.compile(entry.group(1).replace("(?<", "(?P<")), entry.group(2)


def _apply(pattern: re.Pattern[str], value: str, text: str) -> str:
    match = pattern.match(text)
    if not match:
        return text
    return re.sub(r"\$\{(\w+)\}", lambda m: match.group(m.group(1)), value)


@pytest.mark.parametrize("relative", CONFIGS)
def test_the_api_format_logs_only_the_redacted_request_and_referrer(relative: str):
    fmt = re.search(r"log_format\s+ot_api\s+([^;]+);", _config(relative))
    assert fmt, f"{relative}: no ot_api log_format"
    fields = set(re.findall(r"\$\w+", fmt.group(1)))
    assert {"$ot_logged_request", "$ot_logged_referer"} <= fields
    assert not fields & {"$request", "$request_uri", "$uri", "$http_referer", "$args"}


@pytest.mark.parametrize("relative", CONFIGS)
@pytest.mark.parametrize(
    ("source", "target", "line"),
    [
        ("$request", "$ot_logged_request", "GET /api/files/{f}/hls/{t}/{tail} HTTP/1.1"),
        ("$http_referer", "$ot_logged_referer", "https://ot.example/api/files/{f}/hls/{t}/{tail}"),
    ],
)
@pytest.mark.parametrize("tail", ["main.m3u8", "init.mp4", "seg/7.m4s", "seg/7.m4s?r=1"])
def test_the_maps_replace_the_token_segment(relative, source, target, line, tail):
    pattern, value = _map(_config(relative), source, target)
    logged = _apply(pattern, value, line.format(f=_FILE, t=_TOKEN, tail=tail))
    assert _TOKEN not in logged
    assert logged == line.format(f=_FILE, t=REDACTED_PATH_SEGMENT, tail=tail)


@pytest.mark.parametrize("relative", CONFIGS)
def test_other_requests_pass_through_the_map_unchanged(relative: str):
    pattern, value = _map(_config(relative), "$request", "$ot_logged_request")
    for line in (
        f"GET /api/files/{_FILE}/stream-url?media_type=video HTTP/1.1",
        "POST /api/auth/login HTTP/1.1",
    ):
        assert _apply(pattern, value, line) == line


@pytest.mark.parametrize("relative", CONFIGS)
def test_every_server_that_proxies_the_api_logs_with_the_api_format(relative: str):
    text = _config(relative)
    servers = [s for s in _blocks(text, r"\bserver\s*") if re.search(r"location\s+/api/\s*\{", s)]
    assert servers, f"{relative}: no server proxies /api/"
    http_level = "".join(_top_level(b) for b in _blocks(text, r"\bhttp\s*")) or _top_level(text)
    for server in servers:
        own = re.findall(r"access_log\s+([^;]+);", _top_level(server))
        inherited = re.findall(r"access_log\s+([^;]+);", http_level)
        effective = own or inherited
        assert effective, f"{relative}: a server proxying /api/ has no access_log"
        for directive in effective:
            parts = directive.split()
            assert len(parts) >= 2 and parts[1] == "ot_api", (
                f"{relative}: /api/ logs with {directive!r}, not ot_api"
            )


@pytest.mark.parametrize("relative", CONFIGS)
def test_no_access_log_falls_back_to_the_combined_format(relative: str):
    directives = re.findall(r"access_log\s+([^;]+);", _config(relative))
    assert directives, f"{relative}: no access_log directive"
    for directive in directives:
        parts = directive.split()
        assert parts == ["off"] or (len(parts) >= 2 and parts[1] in ALLOWED_FORMATS), (
            f"{relative}: access_log {directive!r} logs the raw request line"
        )
