"""Playback path tokens: forged, tampered, expired and cross-file tokens all verify as ``None``.

DEFECT THIS CATCHES: a segment URL is a bearer credential in a path. If the signature did not
cover every field, or an expired or edited token still verified, a URL could be reused for
another file or after its lifetime.
"""

from __future__ import annotations

import base64
import dataclasses
import json
import time

import pytest

from app.services.playback import tokens

pytestmark = pytest.mark.unit

_NOW = 1_800_000_000


_BASE = tokens.PlaybackToken(
    file_uuid="5b1b7b1e-9f0e-4f6c-8a0f-0d2b2f0f1c11",
    user_id=7,
    owner_id=7,
    org_id=None,
    session_id="9d6f2b0e-0000-4000-8000-000000000001",
    route="hls_video",
    audio_stream_index=None,
    max_height=720,
    expires_at=_NOW + 3600,
    segment_count=100,
)


def _token(**overrides) -> tokens.PlaybackToken:
    return dataclasses.replace(_BASE, **overrides)


def test_a_token_round_trips_every_field():
    original = _token(org_id=4, audio_stream_index=2, route="hls_audio", video_encoder="auto")
    assert tokens.verify(tokens.issue(original), now=_NOW) == original


def test_a_personal_file_round_trips_a_null_org():
    verified = tokens.verify(tokens.issue(_token(org_id=None)), now=_NOW)
    assert verified is not None
    assert verified.org_id is None


def test_an_expired_token_is_refused_at_and_after_its_expiry():
    raw = tokens.issue(_token(expires_at=_NOW + 10))
    assert tokens.verify(raw, now=_NOW + 9) is not None
    assert tokens.verify(raw, now=_NOW + 10) is None
    assert tokens.verify(raw, now=_NOW + 11) is None


def test_editing_any_payload_field_breaks_the_signature():
    raw = tokens.issue(_token())
    body, _, signature = raw.partition(".")
    payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    for key, value in (
        ("f", "00000000-0000-4000-8000-000000000000"),
        ("u", 8),
        ("w", 8),
        ("o", 1),
        ("d", "auto"),
    ):
        forged = dict(payload, **{key: value})
        forged_body = (
            base64.urlsafe_b64encode(json.dumps(forged, separators=(",", ":")).encode())
            .rstrip(b"=")
            .decode()
        )
        assert tokens.verify(f"{forged_body}.{signature}", now=_NOW) is None, key


def test_a_signature_from_another_key_is_refused(monkeypatch):
    raw = tokens.issue(_token())
    monkeypatch.setattr(tokens.settings, "JWT_SECRET_KEY", "a-different-secret")
    assert tokens.verify(raw, now=_NOW) is None


@pytest.mark.parametrize(
    "raw",
    ["", ".", "abc", "a.b.c", "!!!.!!!", "x" * 2000, "e30.0000", "e30."],
)
def test_malformed_tokens_are_refused_without_raising(raw):
    assert tokens.verify(raw, now=_NOW) is None


def test_a_payload_missing_fields_is_refused_even_when_signed():
    body = base64.urlsafe_b64encode(b'{"f":"x"}').rstrip(b"=").decode()
    signature = tokens._sign(b'{"f":"x"}')
    assert tokens.verify(f"{body}.{signature}", now=_NOW) is None


def test_verify_defaults_to_the_wall_clock():
    assert tokens.verify(tokens.issue(_token(expires_at=int(time.time()) + 60))) is not None
    assert tokens.verify(tokens.issue(_token(expires_at=int(time.time()) - 1))) is None


def test_a_stored_render_token_says_so_and_a_token_without_a_source_is_an_engine_session():
    """The proxy reads ``source`` to pick object storage over the engine: it is signed like the rest."""
    stored = tokens.verify(tokens.issue(_token(source=tokens.SOURCE_STORED)), now=_NOW)
    assert stored is not None and stored.source == tokens.SOURCE_STORED

    payload = json.loads(base64.urlsafe_b64decode(tokens.issue(_BASE).split(".")[0] + "=="))
    del payload["r"]
    body = json.dumps(payload, separators=(",", ":")).encode()
    legacy = f"{tokens._b64(body)}.{tokens._sign(body)}"
    verified = tokens.verify(legacy, now=_NOW)
    assert verified is not None and verified.source == tokens.SOURCE_ENGINE


def test_a_signed_token_with_an_unknown_source_is_refused():
    assert tokens.verify(tokens.issue(_token(source="somewhere")), now=_NOW) is None
