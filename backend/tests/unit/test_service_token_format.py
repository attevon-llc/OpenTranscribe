"""Wire format of a service token: ``otst_<32 hex uuid>_<43 char secret>`` (issue #1393)."""

from __future__ import annotations

import hashlib
import hmac
import uuid

import pytest

from app.auth import bearer_secret
from app.auth import service_token_format as fmt

_UUID = uuid.UUID("0190a5b2-7c1d-7e3f-8a9b-0c1d2e3f4a5b")
_SECRET = "A-b_" + "x" * 39


def test_build_then_parse_round_trips_a_secret_with_dash_and_underscore() -> None:
    raw = fmt.build(_UUID, _SECRET)
    assert raw == f"otst_{_UUID.hex}_{_SECRET}"
    assert fmt.parse(raw) == (_UUID, _SECRET)


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        f"otsx_{_UUID.hex}_{_SECRET}",  # wrong prefix
        f"otst_{_UUID.hex.upper()}_{_SECRET}",  # uppercase hex
        f"otst_{_UUID.hex}_{_SECRET[:-1]}",  # short secret
        f"otst_{_UUID.hex}_{_SECRET}x",  # long secret
        f"otst_{_UUID.hex}_{_SECRET}_extra",  # extra segment
        f" otst_{_UUID.hex}_{_SECRET}",  # leading whitespace
        f"otst_{_UUID.hex}_{_SECRET}\n",  # trailing newline
        f"otst_{_UUID.hex[:-1]}_{_SECRET}",  # short id
        f"otst_{_UUID.hex}_{'x' * 42}+",  # non-url-safe char
    ],
)
def test_every_malformed_shape_parses_to_none(raw) -> None:
    assert fmt.parse(raw) is None


def test_looks_like_is_a_prefix_test_only() -> None:
    assert fmt.looks_like_service_token("otst_anything")
    assert not fmt.looks_like_service_token("eyJhbGciOi")
    assert not fmt.looks_like_service_token(None)
    assert not fmt.looks_like_service_token("")


def test_digest_is_sha256_hex_of_the_full_token() -> None:
    raw = fmt.build(_UUID, _SECRET)
    assert fmt.digest(raw) == hashlib.sha256(raw.encode()).hexdigest()


def test_digest_matches_compares_in_constant_time(monkeypatch) -> None:
    seen: list[tuple[str, str]] = []
    real = hmac.compare_digest

    def spy(a, b):
        seen.append((a, b))
        return real(a, b)

    monkeypatch.setattr(bearer_secret.hmac, "compare_digest", spy)
    raw = fmt.build(_UUID, _SECRET)
    stored = fmt.digest(raw)
    assert fmt.digest_matches(raw, stored) is True
    assert fmt.digest_matches(raw + "x", stored) is False
    assert len(seen) == 2
    assert seen[0] == (stored, stored)
