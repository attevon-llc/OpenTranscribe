"""Speaker-index writes refuse vectors from a model ``speakers_v5`` does not hold (plan §7.3 item 3).

A writer that knows which model produced its vector passes the revision; one that is not
``speakers_v5`` ``_meta.model_revision`` is refused (an ERROR log line and a refusal value,
never an exception), so a stray legacy producer cannot mix two embedding spaces in one index.
The expected revision is read from ``_meta`` once per ``CACHE_TTL_S``.
"""

from __future__ import annotations

import logging

import pytest

from app.services.opensearch_service import client as os_client
from app.services.opensearch_service import profiles
from app.services.opensearch_service import speaker_space
from app.services.opensearch_service import speaker_write

pytestmark = pytest.mark.unit

_REV = "avencera/speakrs-models@67f963b6a1d94fcd4678948237b3cc8bd69bf1d8"
_LEGACY = "pyannote/wespeaker-voxceleb-resnet34-LM"
_VECTOR = [1.0] + [0.0] * 255


class _Indices:
    def __init__(self, owner):
        self.owner = owner

    def get_mapping(self, index):
        self.owner.mapping_reads += 1
        return {index: {"mappings": {"_meta": {"model_revision": _REV}}}}

    def exists(self, index):
        return True


class _Client:
    def __init__(self):
        self.mapping_reads = 0
        self.bulks: list[list] = []
        self.indexed: list[str] = []
        self.indices = _Indices(self)

    def bulk(self, body, **_kw):
        self.bulks.append(body)
        return {"errors": False, "items": []}

    def index(self, **kw):
        self.indexed.append(kw["id"])
        return {"result": "created"}


@pytest.fixture
def cluster(monkeypatch):
    fake = _Client()
    monkeypatch.setattr(os_client, "opensearch_client", fake)
    monkeypatch.setattr(speaker_space, "_cache", None)
    monkeypatch.setattr(speaker_write, "assert_voiceprint_write_allowed", lambda *a, **k: True)
    monkeypatch.setattr(speaker_write, "_declined_files_of", lambda data: set())
    monkeypatch.setattr(speaker_write, "availability_by_file", lambda ids: {})
    monkeypatch.setattr(speaker_write, "has_voiceprint_consent_hooks", lambda: False)
    monkeypatch.setattr(speaker_write, "ensure_indices_exist", lambda: None)
    monkeypatch.setattr(profiles, "ensure_indices_exist", lambda: None, raising=False)
    return fake


def _doc() -> dict:
    return {
        "speaker_uuid": "s-1",
        "speaker_id": 1,
        "user_id": 7,
        "name": "SPEAKER_00",
        "embedding": list(_VECTOR),
        "media_file_id": 3,
    }


def test_a_batch_from_another_model_is_refused_and_logged(cluster, caplog):
    with caplog.at_level(logging.ERROR):
        response = speaker_write.bulk_add_speaker_embeddings_v4([_doc()], model_revision=_LEGACY)
    assert response is None and cluster.bulks == []
    assert any(_LEGACY in r.getMessage() for r in caplog.records if r.levelno == logging.ERROR)


def test_a_batch_from_the_index_model_is_written(cluster):
    response = speaker_write.bulk_add_speaker_embeddings_v4([_doc()], model_revision=_REV)
    assert response is not None and len(cluster.bulks) == 1


def test_a_derived_vector_declares_no_producer_and_is_written(cluster):
    assert speaker_write.bulk_add_speaker_embeddings_v4([_doc()]) is not None
    assert len(cluster.bulks) == 1


def test_a_single_write_from_another_model_is_refused_before_it_reaches_the_index(cluster):
    result = speaker_write.add_speaker_embedding(
        speaker_id=1,
        speaker_uuid="s-1",
        user_id=7,
        name="SPEAKER_00",
        embedding=list(_VECTOR),
        model_revision=_LEGACY,
    )
    assert result is None and cluster.indexed == []


def test_a_profile_vector_from_another_model_is_refused(cluster):
    stored = profiles.store_profile_embedding(
        profile_id=1,
        profile_uuid="p-1",
        profile_name="Pat",
        embedding=list(_VECTOR),
        speaker_count=2,
        user_id=7,
        model_revision=_LEGACY,
    )
    assert stored is False and cluster.indexed == []


def test_the_expected_revision_is_read_once_per_ttl(cluster, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(speaker_space.time, "monotonic", lambda: now[0])
    for _ in range(3):
        assert speaker_space.expected_revision() == _REV
    assert cluster.mapping_reads == 1
    now[0] += speaker_space.CACHE_TTL_S + 1
    speaker_space.expected_revision()
    assert cluster.mapping_reads == 2
