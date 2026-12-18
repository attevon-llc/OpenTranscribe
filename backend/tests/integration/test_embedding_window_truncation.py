"""The digest size constant, checked against the embedder the app actually ships.

``app/services/ingest_artifacts/sizing.py`` derives the digest section budget from a
measurement of ``all-MiniLM-L6-v2`` as OpenSearch ML Commons deployed it: it truncates at
**128 wordpieces**, not the ~256 the #383 review addendum (G8) assumed. That number is the
difference between a digest whose vector represents the whole digest and one whose vector
represents its opening — and the failure is completely silent, because a truncated embedding is
a perfectly valid embedding of the wrong text.

So the constant needs a test that talks to the embedder. Since v0.8.0 that is the engine's
``/v1/embeddings`` (``SEARCH_EMBEDDING_PROVIDER=remote``): a fresh install deploys no ML Commons
model at all, and the app cuts every text to the spec's window client-side before the engine sees
it (``app/services/embeddings/truncation.py``), because the engine, like TEI, would otherwise
embed the model's own 256. The window measured here is therefore that whole path, through
``factory.get_embedding_provider()`` — the provider search indexing and queries use. On an install
that still adopts an ML Commons model the same call returns the OpenSearch provider, and the
deployed model is measured instead. Either way a provider that cannot embed FAILS with its reason:
this module used to look only for an ML Commons model and skipped on every fresh stack, which put
five skips into the integration phase's ceiling of 0.

Point at an isolated stack, never the shared dev one::

    OPENSEARCH_PORT=5280 pytest backend/tests/integration/test_embedding_window_truncation.py \\
        -m integration
"""

from __future__ import annotations

import math

import pytest

from app.services.ingest_artifacts import sizing
from app.services.ingest_artifacts.index_mapping import build_embedding_text
from tests.fixtures.helpers import estimate_wordpieces

pytestmark = pytest.mark.integration

#: Rare enough that any model able to see it must move its vector.
TAIL = "zebra kaleidoscope quantum marmalade"

#: Common single-wordpiece words, so word count tracks wordpiece count closely.
FILLER = [
    "the",
    "project",
    "team",
    "met",
    "to",
    "review",
    "the",
    "budget",
    "and",
    "the",
    "schedule",
    "for",
    "the",
    "next",
    "release",
    "we",
    "agreed",
    "that",
    "the",
    "plan",
    "is",
    "fine",
    "and",
    "that",
    "the",
    "work",
    "will",
    "start",
    "on",
    "monday",
]


@pytest.fixture(scope="module")
def embedder():
    """``(texts) -> vectors`` through the provider the app embeds search vectors with.

    No try/except: an ``EmbeddingProviderError`` (engine down, no deployed model on the legacy
    provider) is a real failure of a correctly provisioned stack and must be seen as one.
    """
    from app.services.embeddings import factory

    provider = factory.get_embedding_provider()
    probe = provider.embed_documents(["probe"])
    assert len(probe) == 1 and len(probe[0]) == provider.spec.dimension, (
        f"{type(provider).__name__} returned {len(probe)} vectors for one probe text"
    )
    return provider.embed_documents


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


def _words(count: int) -> str:
    return " ".join((FILLER * (count // len(FILLER) + 1))[:count])


def test_the_model_does_truncate_beyond_the_measured_window(embedder):
    """The negative control for every other test here.

    Without it, "a max-length section is not truncated" would pass just as happily against
    a model that never truncates anything — which is exactly the assertion-against-an-empty
    -index failure mode issue #431 exists for.
    """
    over = _words(sizing.EMBEDDING_CONTENT_WORDPIECES + 60)
    a, b = embedder([over, f"{over} {TAIL}"])
    assert _cosine(a, b) >= 0.999999, (
        "appending distinctive words to an over-long text still moved the vector — the "
        "embedder's window is LARGER than sizing.py assumes, so the derived digest "
        "budget is stale (the window is EmbeddingSpec.window_tokens, cut client-side by "
        "app/services/embeddings/truncation.py)"
    )


def test_text_inside_the_window_is_not_truncated(embedder):
    """The other side of the control: below the limit, appending must change the vector."""
    under = _words(40)
    a, b = embedder([under, f"{under} {TAIL}"])
    assert _cosine(a, b) < 0.99, "the model appears to ignore appended text entirely"


def test_the_declared_window_matches_the_embedder(embedder):
    """Binary-search the real cutoff and compare it to the constant sizing.py derives from.

    A tolerance of ±4 words absorbs the filler vocabulary's wordpiece ratio without
    absorbing the 2x error the addendum's 256 would represent.
    """
    low, high = 1, 400
    while low + 1 < high:
        mid = (low + high) // 2
        prefix = _words(mid)
        a, b = embedder([prefix, f"{prefix} {TAIL}"])
        if _cosine(a, b) >= 0.999999:
            high = mid
        else:
            low = mid

    assert abs(high - sizing.EMBEDDING_CONTENT_WORDPIECES) <= 4, (
        f"the embedder truncates at ~{high} single-wordpiece words but sizing.py "
        f"declares a {sizing.EMBEDDING_CONTENT_WORDPIECES}-wordpiece content budget"
    )


def test_a_maximum_length_digest_document_survives_whole(embedder):
    """The property the constant exists to guarantee, end to end.

    A worst-case section — the hard word cap, a long title, a six-name roster — must still
    be entirely inside the window, i.e. appending to it MUST move its vector.
    """
    body = _words(sizing.DIGEST_SECTION_MAX_WORDS)
    embedding_text = build_embedding_text(
        title="Quarterly planning and budget review",
        recorded_at="2026-08-12",
        roster=["Dana", "Marcus", "Priya", "Sam", "Alex", "Robin"],
        body=body,
    )
    a, b = embedder([embedding_text, f"{embedding_text} {TAIL}"])
    assert _cosine(a, b) < 0.999999, (
        "a maximum-length digest document is already at the truncation boundary — its "
        "tail is not contributing to its own embedding"
    )


def test_the_wordpiece_estimate_is_conservative_on_real_transcript_prose(embedder):
    """``estimate_wordpieces`` must over-count, never under-count.

    It is calibrated on raw ASR text, which carries more punctuation tokens than digest
    prose. Under-counting would let a section past the cap and truncate silently.
    """
    sample = (
        "We agreed to move the launch to November and revisit the marketing budget once "
        "engineering confirms the date, because the awareness campaign only pays for "
        "itself if it runs into the launch window itself."
    )
    estimated = estimate_wordpieces(sample)
    assert estimated >= len(sample.split()), "the estimate is below one piece per word"
    # And the model agrees this length is inside the window.
    a, b = embedder([sample, f"{sample} {TAIL}"])
    assert _cosine(a, b) < 0.999999
