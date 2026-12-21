"""The startup parity check refuses an app provider whose vectors drift (#1232, plan 2.3).

Switching ``opensearch`` -> ``remote`` on an existing index promises no re-embedding,
which only holds when the new provider reproduces the stored vectors. The bar is a minimum
cosine of 0.9999 over the committed probe set. These fakes return vectors rotated by an exact
angle, so the test pins the threshold itself, not an approximation of it.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence

import pytest

from app.services.embeddings import parity
from app.services.embeddings.types import EmbeddingProviderError
from app.services.embeddings.types import EmbeddingSpec
from app.services.embeddings.types import ProviderHealth

_DIM = 8


def _spec(provider: str, dimension: int = _DIM) -> EmbeddingSpec:
    return EmbeddingSpec(
        model="sentence-transformers/all-MiniLM-L6-v2",
        revision=None,
        dimension=dimension,
        window_tokens=128,
        space_type="cosinesimil",
        provider=provider,
    )


def _base_vector(text: str) -> list[float]:
    seed = sum(ord(c) for c in text) % 97 + 1
    raw = [math.sin(seed * (i + 1)) for i in range(_DIM)]
    norm = math.sqrt(sum(x * x for x in raw))
    return [x / norm for x in raw]


def _rotated(vector: list[float], cosine: float) -> list[float]:
    """A unit vector whose cosine with ``vector`` is exactly ``cosine``."""
    other = [0.0] * _DIM
    other[0] = 1.0
    dot = sum(a * b for a, b in zip(vector, other, strict=True))
    ortho = [o - dot * v for o, v in zip(other, vector, strict=True)]
    norm = math.sqrt(sum(x * x for x in ortho))
    ortho = [x / norm for x in ortho]
    sine = math.sqrt(1.0 - cosine * cosine)
    return [cosine * v + sine * o for v, o in zip(vector, ortho, strict=True)]


class _FakeProvider:
    server_side = False

    def __init__(self, spec: EmbeddingSpec, cosine: float | None = None) -> None:
        self.spec = spec
        self._cosine = cosine

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        vectors = [_base_vector(t) for t in texts]
        if self._cosine is None:
            return vectors
        return [_rotated(v, self._cosine) for v in vectors]

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]

    def health(self) -> ProviderHealth:
        return ProviderHealth(ok=True, detail="fake")


_TEXTS = ["alpha meeting notes", "budget review", "pricing decision", "next steps"]


def test_drift_below_the_bar_is_refused() -> None:
    verdict = parity.check_parity(
        _FakeProvider(_spec("remote"), cosine=0.9998), _FakeProvider(_spec("opensearch")), _TEXTS
    )

    assert verdict.state == parity.PARITY_REFUSED
    assert verdict.ok is False
    assert verdict.min_cosine == pytest.approx(0.9998, abs=1e-9)


def test_drift_inside_the_bar_is_accepted() -> None:
    verdict = parity.check_parity(
        _FakeProvider(_spec("remote"), cosine=0.99995), _FakeProvider(_spec("opensearch")), _TEXTS
    )

    assert verdict.state == parity.PARITY_OK
    assert verdict.ok is True
    assert verdict.min_cosine == pytest.approx(0.99995, abs=1e-9)


def test_one_bad_probe_is_enough_to_refuse() -> None:
    class _OneBad(_FakeProvider):
        def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
            vectors = [_base_vector(t) for t in texts]
            vectors[-1] = _rotated(vectors[-1], 0.99)
            return vectors

    verdict = parity.check_parity(
        _OneBad(_spec("remote")), _FakeProvider(_spec("opensearch")), _TEXTS
    )

    assert verdict.state == parity.PARITY_REFUSED
    assert verdict.min_cosine == pytest.approx(0.99, abs=1e-9)


def test_dimension_mismatch_is_refused_without_comparing() -> None:
    verdict = parity.check_parity(
        _FakeProvider(_spec("remote", dimension=_DIM * 2)),
        _FakeProvider(_spec("opensearch")),
        _TEXTS,
    )

    assert verdict.state == parity.PARITY_REFUSED
    assert "dimension" in verdict.detail


def test_no_reference_model_means_not_applicable() -> None:
    verdict = parity.check_parity(_FakeProvider(_spec("remote")), None, _TEXTS)

    assert verdict.state == parity.PARITY_NOT_APPLICABLE
    assert verdict.ok is True


def _failing_candidate(reason: str) -> _FakeProvider:
    class _Down(_FakeProvider):
        def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
            raise EmbeddingProviderError("embed failed", reason=reason)

    return _Down(_spec("remote"))


def test_a_failing_candidate_is_refused_not_raised() -> None:
    verdict = parity.check_parity(
        _failing_candidate("bad_response"), _FakeProvider(_spec("opensearch")), _TEXTS
    )

    assert verdict.state == parity.PARITY_REFUSED
    assert verdict.ok is False
    assert "bad_response" in verdict.detail


@pytest.mark.parametrize("reason", ["timeout", "http_503", "connection"])
def test_a_candidate_that_cannot_serve_yet_is_unavailable_not_refused(reason: str) -> None:
    """An engine still loading its model was never compared: no verdict, checked again later."""
    verdict = parity.check_parity(
        _failing_candidate(reason), _FakeProvider(_spec("opensearch")), _TEXTS
    )

    assert verdict.state == parity.PARITY_UNAVAILABLE
    assert verdict.ok is False
    assert reason in verdict.detail


def test_committed_probe_set_covers_5_to_400_words() -> None:
    texts = parity.load_probe_texts()

    assert len(texts) == 64
    lengths = [len(t.split()) for t in texts]
    assert min(lengths) <= 5
    assert max(lengths) >= 400
    assert len(set(texts)) == len(texts)
    # The file is the one the module reads, not a copy.
    raw = json.loads(parity.PROBE_PATH.read_text())
    assert raw["texts"] == texts
