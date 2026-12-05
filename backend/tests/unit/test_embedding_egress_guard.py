"""Embedding sends UNREDACTED transcript text, so a remote URL must be ours (#1232, D6).

The guard reuses ``redaction.llm_guard``'s address classification (the chat egress rule) rather
than a second classifier, and fails closed: a public or unparseable URL is refused unless the
operator sets ``SEARCH_EMBEDDING_ALLOW_REMOTE_EGRESS``.
"""

from __future__ import annotations

import pytest

from app.services.embeddings.egress import EmbeddingEgressRefusedError
from app.services.embeddings.egress import assert_endpoints_allowed


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8080",
        "http://localhost:8080",
        "http://10.1.2.3:8080",
        "http://192.168.1.20/v1",
        "http://172.16.0.5:80",
        "http://169.254.10.10:8080",
        "http://text-embeddings:80",
    ],
)
def test_local_endpoints_are_accepted(url: str) -> None:
    assert_endpoints_allowed([url], allow_remote=False)


@pytest.mark.parametrize(
    "url",
    ["https://8.8.8.8/v1", "https://1.1.1.1:443", "not a url", ""],
)
def test_public_or_unparseable_endpoints_are_refused(url: str) -> None:
    with pytest.raises(EmbeddingEgressRefusedError):
        assert_endpoints_allowed([url], allow_remote=False)


def test_one_public_url_among_local_ones_refuses_all() -> None:
    with pytest.raises(EmbeddingEgressRefusedError, match="8.8.8.8"):
        assert_endpoints_allowed(["http://10.0.0.1", "https://8.8.8.8"], allow_remote=False)


def test_operator_flag_allows_a_public_endpoint() -> None:
    assert_endpoints_allowed(["https://8.8.8.8/v1"], allow_remote=True)


def test_the_refusal_never_echoes_the_api_key_in_a_url() -> None:
    with pytest.raises(EmbeddingEgressRefusedError) as exc:
        assert_endpoints_allowed(["https://user:s3cret@8.8.8.8/v1"], allow_remote=False)

    assert "s3cret" not in str(exc.value)
