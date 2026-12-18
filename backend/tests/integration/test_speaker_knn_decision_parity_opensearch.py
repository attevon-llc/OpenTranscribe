"""The speaker kNN index decides what a brute-force scan decides (issue #624, fixture).

Real voiceprints from the speaker bank are indexed as the app stores them: one speaker document
per voiceprint and one ``profile`` centroid per participant, in ONE index. Each production
reader is then asked about a voiceprint and compared with a numpy scan.

Three separate claims, because they fail for different reasons (HNSW is approximate, so the
ranked lists are NOT claimed equal):

* SCORE parity: the similarity a reader returns is the raw cosine of that pair, 1e-5. Catches a
  missing or doubled ``(1 + cos) / 2`` conversion.
* DECISION parity: the confidence tier (``SPEAKER_CONFIDENCE_HIGH`` / ``_MEDIUM``) of the top
  match equals the brute-force one. A profile centroid, the mean of its members, ranks first
  for its own members, so this is also the E-4 regression: a centroid hid the speaker behind it.
* the CONTROLS that keep the first two honest (the raw score really differs from the cosine, the
  corpus really spans the range, a centroid really outranks speakers, an empty corpus raises).

The baseline is raw cosine from numpy (``float(a @ b)`` on unit vectors) and the index side is
read through the production functions, never ``hit["_score"]`` (only the trap control does).

Needs a reachable OpenSearch and the bank. Point it at an isolated stack, never the live one::

    OPENSEARCH_PORT=5280 pytest backend/tests/integration/test_speaker_knn_decision_parity_opensearch.py -m integration
"""

from __future__ import annotations

import os
import uuid as uuid_pkg

import numpy as np
import pytest

from app.core.constants.speaker_matching import SPEAKER_CONFIDENCE_HIGH
from app.core.constants.speaker_matching import SPEAKER_CONFIDENCE_MEDIUM
from tests.fixtures.opensearch_test_index import create_test_index
from tests.fixtures.opensearch_test_index import delete_test_index
from tests.fixtures.speaker_bank_vectors import EMBEDDING_DIMENSION
from tests.fixtures.speaker_bank_vectors import BankSpeaker
from tests.fixtures.speaker_bank_vectors import _validated
from tests.fixtures.speaker_bank_vectors import load_reference_speakers

_OPENSEARCH_ABSENT = os.environ.get("SKIP_OPENSEARCH", "True").lower() == "true"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        _OPENSEARCH_ABSENT,
        reason="No OpenSearch reachable (SKIP_OPENSEARCH): the index under test is a cluster's.",
    ),
]

USER_ID = 910001
QUERIES = 60
SCORE_TOLERANCE = 1e-5
#: A brute-force winner this far ahead of the runner-up must also be the index's winner.
CLEAR_MARGIN = 0.02


def _tier(cosine: float) -> str:
    if cosine >= SPEAKER_CONFIDENCE_HIGH:
        return "high"
    return "medium" if cosine >= SPEAKER_CONFIDENCE_MEDIUM else "none"


class _Corpus:
    """The indexed corpus and its numpy ground truth."""

    def __init__(self, speakers: list[BankSpeaker]) -> None:
        self.speakers = speakers
        self.vectors = np.vstack([s.vector for s in speakers])
        self.speaker_cosines = self.vectors @ self.vectors.T
        self.participants = sorted({s.participant_id for s in speakers})
        members = {
            p: [i for i, s in enumerate(speakers) if s.participant_id == p]
            for p in self.participants
        }
        self.centroids = {}
        for participant, idx in members.items():
            mean = self.vectors[idx].mean(axis=0)
            self.centroids[participant] = mean / np.linalg.norm(mean)
        self.centroid_matrix = np.vstack([self.centroids[p] for p in self.participants])

    def best_other_speaker(self, query: int) -> tuple[int, float, float]:
        """``(index, cosine, margin to the runner-up)`` among the OTHER speakers."""
        scores = self.speaker_cosines[query].copy()
        scores[query] = -np.inf
        order = np.argsort(scores)[::-1]
        return int(order[0]), float(scores[order[0]]), float(scores[order[0]] - scores[order[1]])


@pytest.fixture(scope="module")
def corpus() -> _Corpus:
    return _Corpus(load_reference_speakers())


@pytest.fixture
def index(corpus, monkeypatch):
    from opensearchpy.helpers import bulk

    from app.services.opensearch_service import clusters
    from app.services.opensearch_service import get_opensearch_client
    from app.services.opensearch_service import matching
    from app.services.opensearch_service import profiles
    from app.services.opensearch_service import speaker_tenancy
    from app.services.opensearch_service.indices import speaker_index_body

    client = get_opensearch_client()
    assert client is not None, "SKIP_OPENSEARCH said a cluster was reachable but it is not"
    name = f"test_knn_parity_{uuid_pkg.uuid4().hex[:12]}"
    monkeypatch.setattr(speaker_tenancy, "_org_file_ids_of", lambda _user_ids: [])
    for module in (matching, clusters):
        monkeypatch.setattr(module, "get_active_speaker_index", lambda: name)
        monkeypatch.setattr(module, "ensure_indices_exist", lambda: None)
    monkeypatch.setattr(profiles, "get_speaker_index", lambda: name)
    monkeypatch.setattr(profiles, "ensure_indices_exist", lambda: None)

    docs = [
        {
            "_index": name,
            "_source": {
                "speaker_id": i,
                "speaker_uuid": f"spk-{i}",
                "user_id": USER_ID,
                "name": s.participant_id,
                "embedding": s.vector.tolist(),
            },
        }
        for i, s in enumerate(corpus.speakers)
    ] + [
        {
            "_index": name,
            "_source": {
                "document_type": "profile",
                "profile_id": p,
                "profile_uuid": f"prof-{p}",
                "profile_name": participant,
                "embedding_count": 1,
                "user_id": USER_ID,
                "embedding": corpus.centroids[participant].tolist(),
            },
        }
        for p, participant in enumerate(corpus.participants)
    ]
    try:
        create_test_index(client, name, speaker_index_body(EMBEDDING_DIMENSION))
        bulk(client, docs, refresh=True)
        yield client, name
    finally:
        delete_test_index(client, name)


def _queries(corpus: _Corpus) -> list[int]:
    rng = np.random.default_rng(624)
    return sorted(
        rng.choice(len(corpus.speakers), size=min(QUERIES, len(corpus.speakers)), replace=False)
    )


def test_find_matching_speaker_decides_what_a_brute_force_scan_decides(corpus, index):
    from app.services.opensearch_service.matching import find_matching_speaker

    returned_top1 = 0
    centroid_first = 0
    for q in _queries(corpus):
        best, cosine, margin = corpus.best_other_speaker(q)
        match = find_matching_speaker(
            corpus.speakers[q].vector.tolist(),
            USER_ID,
            threshold=-1.0,
            exclude_speaker_ids=[q],
            strict=True,
        )
        assert match is not None, (
            f"query {q}: no match although speaker {best} sits at {cosine:.3f}"
        )
        # SCORE parity: whatever the index returned, its confidence is that pair's raw cosine.
        assert match["confidence"] == pytest.approx(
            float(corpus.speaker_cosines[q, match["speaker_id"]]), abs=SCORE_TOLERANCE
        )
        # DECISION parity: the same confidence tier as the scan.
        assert _tier(match["confidence"]) == _tier(cosine), (q, match["confidence"], cosine)
        if margin > CLEAR_MARGIN:
            assert match["speaker_id"] == best, (q, match["speaker_id"], best)
        returned_top1 += match["speaker_id"] == best
        centroid_first += float((corpus.centroid_matrix @ corpus.speakers[q].vector).max()) > cosine

    # Controls: the centroid really outranked a speaker for some queries (so E-4 was exercised),
    # and the index agrees with the scan on most winners (the rest are ANN misses inside a tier).
    assert centroid_first > 0, "no centroid outranked a speaker: this run could not show E-4"
    assert returned_top1 >= 0.8 * len(_queries(corpus))


def test_find_matching_profiles_scores_every_centroid_at_its_raw_cosine(corpus, index):
    from app.services.opensearch_service.profiles import find_matching_profiles

    queries = _queries(corpus)[:20]
    scored = 0
    for q in queries:
        matches = find_matching_profiles(
            corpus.speakers[q].vector.tolist(),
            USER_ID,
            threshold=-1.0,
            size=len(corpus.participants),
            strict=True,
        )
        assert len(matches) == len(corpus.participants)
        for match in matches:
            expected = float(corpus.centroids[match["profile_name"]] @ corpus.speakers[q].vector)
            assert match["similarity"] == pytest.approx(expected, abs=SCORE_TOLERANCE)
            scored += 1

    assert scored == len(queries) * len(corpus.participants)


def test_the_raw_index_score_is_not_a_cosine(corpus, index):
    """Control: comparing the baseline with an unconverted ``_score`` is detectably wrong.

    The query speaker is left out of the search. Its own vector scores cosine 1.0, and the
    index's ``(1 + cos) / 2`` is also 1.0 there, so the two readings could not differ.
    """
    client, name = index
    q = _queries(corpus)[0]
    body = {
        "size": 1,
        "query": {
            "knn": {
                "embedding": {
                    "vector": corpus.speakers[q].vector.tolist(),
                    "k": 1,
                    "filter": {
                        "bool": {
                            "must_not": [
                                {"exists": {"field": "document_type"}},
                                {"term": {"speaker_id": q}},
                            ]
                        }
                    },
                }
            }
        },
    }
    top = client.search(index=name, body=body)["hits"]["hits"][0]
    assert top["_source"]["speaker_id"] != q, "the control must score a different speaker"
    cosine = float(corpus.speaker_cosines[q, top["_source"]["speaker_id"]])

    assert cosine < 1.0 - 10 * SCORE_TOLERANCE, "a cosine of 1.0 is the one point the readings meet"
    assert abs(top["_score"] - cosine) > 10 * SCORE_TOLERANCE


def test_the_corpus_spans_the_cosine_range_where_the_transform_is_not_the_identity(corpus):
    off_diagonal = corpus.speaker_cosines[~np.eye(len(corpus.speakers), dtype=bool)]

    assert off_diagonal.min() < 0.1
    assert off_diagonal.max() > SPEAKER_CONFIDENCE_HIGH


def test_an_empty_corpus_is_refused_not_reported_as_parity():
    with pytest.raises(ValueError, match="void"):
        _validated([])
