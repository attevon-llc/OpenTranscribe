"""Guards the speaker-cluster routes apply before they touch the database (no database here).

* A merge of a cluster into itself is refused whatever spelling the two UUIDs use: Postgres
  and ``parse_uuid_or_none`` accept upper case and bare hex for the same row, and a self-merge
  that got past a plain string compare deleted every member of the cluster.
* The re-cluster threshold the API accepts is the range the service runs (0.5 to 0.95), so an
  out-of-range value is a 422 at the door, not a started task that fails and retries.
"""

from __future__ import annotations

import uuid
from typing import Any
from typing import cast

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api.endpoints.clustering import speaker_clusters
from app.schemas.speaker_cluster import ReclusterRequest

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "spell",
    [str.upper, lambda u: u.replace("-", ""), lambda u: "{" + u + "}"],
    ids=["upper", "bare-hex", "braced"],
)
def test_a_self_merge_is_refused_in_any_uuid_spelling(spell, monkeypatch) -> None:
    def must_not_run(*_a: Any, **_k: Any) -> None:
        raise AssertionError("the self-merge reached the service")

    monkeypatch.setattr(speaker_clusters, "require_voiceprints", must_not_run)
    monkeypatch.setattr(speaker_clusters, "SpeakerClusteringService", must_not_run)
    same = str(uuid.uuid4())

    with pytest.raises(HTTPException) as caught:
        speaker_clusters.merge_clusters(
            same,
            spell(same),
            db=cast(Any, None),
            current_user=cast(Any, None),
            ctx=cast(Any, None),
        )

    assert caught.value.status_code == 400
    assert caught.value.detail == "Cannot merge cluster with itself"


@pytest.mark.parametrize("threshold", [0.49, 0.96, 0.0, 1.0])
def test_a_recluster_threshold_outside_the_service_range_is_refused(threshold) -> None:
    with pytest.raises(ValidationError):
        ReclusterRequest(threshold=threshold)


@pytest.mark.parametrize("threshold", [0.5, 0.75, 0.95, None])
def test_the_service_range_is_accepted(threshold) -> None:
    assert ReclusterRequest(threshold=threshold).threshold == threshold
