"""``speakers_v5``'s body: 256-d cosine kNN on lucene, the tenancy and availability fields, and a
``_meta`` that fingerprints the model (the v0.8.0 speaker-embedding cutover design notes).

OpenSearch docs: "Create index" (``mappings._meta``) and "k-NN vector field type"
(``knn_vector``, ``space_type: cosinesimil``, the lucene engine).
"""

from __future__ import annotations

import dataclasses

import pytest

from app.core import embedding_models
from app.services.opensearch_service import indices
from app.services.search.availability_field import AVAILABILITY_FIELD

pytestmark = pytest.mark.unit

META_KEYS = {
    "embedding_model",
    "model_revision",
    "model_sha256",
    "dim",
    "math",
    "engine_version",
    "created_at",
    "migrated_from",
}


def test_the_embedding_field_is_256d_cosine_on_lucene():
    body = indices.speaker_index_body(256, indices.speaker_index_meta("speakers_v4"))
    embedding = body["mappings"]["properties"]["embedding"]

    assert embedding["type"] == "knn_vector"
    assert embedding["dimension"] == 256 == embedding_models.SPEAKER_EMBEDDING_DIMENSION
    assert embedding["method"]["space_type"] == "cosinesimil"
    assert embedding["method"]["engine"] == "lucene"
    assert body["settings"]["index"]["knn"] is True


def test_the_tenancy_privacy_and_availability_fields_are_mapped():
    properties = indices.speaker_index_body(256)["mappings"]["properties"]

    for field in (
        "document_type",
        "speaker_id",
        "speaker_uuid",
        "profile_id",
        "profile_uuid",
        "user_id",
        "organization_id",
        "media_file_id",
        "collection_ids",
        AVAILABILITY_FIELD,
    ):
        assert field in properties, field
    assert properties["organization_id"] == {"type": "integer"}


def test_meta_carries_every_key_and_the_dimension():
    meta = indices.speaker_index_meta(None)

    assert set(meta) == META_KEYS
    assert meta["dim"] == 256
    assert meta["migrated_from"] is None
    assert indices.speaker_index_meta("speakers_v3")["migrated_from"] == "speakers_v3"
    assert meta["math"] is None and meta["engine_version"] is None, "filled by the run's prepare"


def test_the_model_and_revision_come_from_the_one_pin(monkeypatch):
    pin = dataclasses.replace(
        embedding_models.SPEAKER_EMBEDDING_MODEL,
        embedding_model="vendor/model-x",
        model_revision="rev-123",
        model_sha256="ab" * 32,
    )
    monkeypatch.setattr(embedding_models, "SPEAKER_EMBEDDING_MODEL", pin)

    meta = indices.speaker_index_meta(None)
    body = indices.speaker_index_body(256, meta)

    assert (meta["embedding_model"], meta["model_revision"]) == ("vendor/model-x", "rev-123")
    assert meta["model_sha256"] == "ab" * 32
    assert body["mappings"]["_meta"] == meta


def test_a_body_without_meta_has_none():
    assert "_meta" not in indices.speaker_index_body(256)["mappings"]


def test_the_legacy_dimensions_still_build_for_the_migration_code_until_it_is_deleted():
    assert (
        indices.speaker_index_body(512)["mappings"]["properties"]["embedding"]["dimension"] == 512
    )


def test_the_snapshot_voiceprint_count_pattern_covers_v5():
    """The backup's ``speakers*`` count must include the index every new voiceprint goes to."""
    from fnmatch import fnmatch

    from app.services.backup import opensearch_snapshot

    seen: list[str] = []

    class _Client:
        def count(self, index: str) -> dict[str, int]:
            seen.append(index)
            return {"count": 3}

    assert opensearch_snapshot.voiceprint_doc_count(_Client()) == 3
    assert seen and fnmatch(embedding_models.get_speaker_index_v5(), seen[0])
