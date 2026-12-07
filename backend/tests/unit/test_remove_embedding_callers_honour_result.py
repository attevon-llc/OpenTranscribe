"""Callers of ``remove_*_embedding`` act on the ``False`` it returns (E-5, same shape elsewhere).

``remove_profile_embedding`` / ``remove_speaker_embedding`` return ``False`` when the delete did
not happen. Three callers dropped the value, so a voiceprint that stayed in the index was
neither logged nor counted as left behind.
"""

from __future__ import annotations

import logging
import uuid as uuid_pkg
from types import SimpleNamespace
from typing import Any

import pytest

pytestmark = pytest.mark.unit


def test_a_profile_embedding_that_was_not_removed_is_logged(monkeypatch, caplog):
    from app.services import opensearch_service
    from app.services import profile_embedding_service as pes

    monkeypatch.setattr(opensearch_service, "remove_profile_embedding", lambda _u: False)
    profile: Any = SimpleNamespace(
        id=17, uuid=uuid_pkg.uuid4(), embedding_count=3, last_embedding_update=None
    )

    with caplog.at_level(logging.WARNING, logger=pes.logger.name):
        pes._process_profile_with_no_speakers(profile, 17)

    assert any(str(profile.uuid) in r.getMessage() for r in caplog.records)


def test_a_merge_source_voiceprint_that_stays_is_logged(monkeypatch, caplog):
    from app.api.endpoints import speakers_merge
    from app.services import opensearch_service

    monkeypatch.setattr(
        opensearch_service, "get_speaker_document", lambda _u: {"merged_from": ["src-uuid"]}
    )
    monkeypatch.setattr(opensearch_service, "remove_speaker_embedding", lambda _u: False)

    with caplog.at_level(logging.WARNING, logger=speakers_merge.logger.name):
        speakers_merge._merge_speaker_embeddings("src-uuid", {"uuid": "tgt-uuid", "id": 1})

    assert any("src-uuid" in r.getMessage() for r in caplog.records)


def test_the_consistency_sweep_counts_only_voiceprints_it_removed(monkeypatch):
    from app.tasks import speaker_embedding_consistency as task

    results = {"gone": True, "stays": False}
    monkeypatch.setattr(
        "app.services.opensearch_service.remove_speaker_embedding", lambda u: results[u]
    )

    assert task._remove_voiceprints(["gone", "stays"]) == 1
