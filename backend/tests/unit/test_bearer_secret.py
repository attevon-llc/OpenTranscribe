"""The one SHA-256 digest helper behind every opaque bearer credential (issue #1393).

SCIM tokens already store ``sha256(token).hexdigest()``; service tokens reuse the same
helper, so the SCIM digest must stay byte-identical (no SCIM migration) and the compare
must be the standard library's constant-time one.
"""

from __future__ import annotations

import hashlib

from app.auth import bearer_secret
from app.services.scim import scim_token_service


def test_sha256_hex_is_the_hex_sha256_of_the_utf8_bytes() -> None:
    raw = "ot_scim_abc-DEF_123"
    assert bearer_secret.sha256_hex(raw) == hashlib.sha256(raw.encode("utf-8")).hexdigest()


def test_scim_hash_token_delegates_and_is_unchanged_for_a_fixed_input() -> None:
    # Pinned literal: a stored SCIM digest must keep verifying after the refactor.
    assert scim_token_service.hash_token("ot_scim_fixed-input") == (
        "35c62e6f8c76be5e3cfc2cfa5d1f08535311408def697eb34d0c8e2d5b7abafe"
    )


def test_scim_hash_token_calls_the_shared_helper(monkeypatch) -> None:
    calls: list[str] = []

    def spy(raw: str) -> str:
        calls.append(raw)
        return "x" * 64

    monkeypatch.setattr(scim_token_service, "sha256_hex", spy)
    assert scim_token_service.hash_token("ot_scim_q") == "x" * 64
    assert calls == ["ot_scim_q"]
