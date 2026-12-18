"""One credential scrubber for provider error text, covering every key shape (S3).

The ASR connection-test endpoint had its own ``_sanitize_message`` beside
``services/asr/base.py::sanitize_provider_error``, and the two disagreed: each kept a
shape the other removed (``sk_live_``; upper-case ``SK-``; a lower-case ``bearer``), and
neither knew Groq ``gsk_``, AWS access key ids or xAI ``xai-`` keys. The connection
test returns its text to the caller, so a credential a vendor echoed back (one other
than the key being tested, which is replaced by exact match first) reached the response.
"""

from __future__ import annotations

import pytest

from app.api.endpoints.asr import asr_connection_tests
from app.services.asr.base import sanitize_provider_error

# Built from parts so the secrets scanner does not read a fixture as a real AWS key id.
FAKE_AWS_KEY_ID = "AKIA" + "ABCDEFGHIJKLMNOP"


@pytest.mark.parametrize(
    ("leaked", "kept_prefix"),
    [
        ("sk-abc123def456", "sk-"),
        ("SK-UPPER123SECRET", "SK-"),
        ("sk_live_abc123", "sk_live_"),
        ("sk_test_abc123", "sk_test_"),
        ("dg_abc123", "dg_"),
        ("aai_abc123", "aai_"),
        ("gsk_abc123secret", "gsk_"),
        ("xai-abc123secret", "xai-"),
        (FAKE_AWS_KEY_ID, "AKIA"),
    ],
)
def test_every_known_key_shape_is_scrubbed(leaked, kept_prefix):
    secret = leaked[len(kept_prefix) :]
    out = sanitize_provider_error(f"upstream said: invalid key {leaked} (code 401)")

    assert secret not in out
    assert f"{kept_prefix}***" in out


@pytest.mark.parametrize("scheme", ["Bearer", "bearer", "BEARER"])
def test_bearer_values_are_scrubbed_in_any_case(scheme):
    out = sanitize_provider_error(f"Authorization: {scheme} tok_abc123")

    assert "tok_abc123" not in out
    assert f"{scheme} ***" in out


def test_ordinary_text_is_left_alone():
    """Control: the scrubber must not eat words that merely look like a prefix."""
    message = "Asking for a task-force review: skip the risk-based AKIA check later"
    assert sanitize_provider_error(message) == message


def test_the_connection_test_endpoint_has_no_scrubber_of_its_own():
    assert not hasattr(asr_connection_tests, "_sanitize_message")
    assert asr_connection_tests.sanitize_provider_error is sanitize_provider_error
