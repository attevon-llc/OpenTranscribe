"""FileIndexMetadata: the per-file fields every index writer stamps, and how they are shaped."""

import dataclasses

import pytest

from app.services.search.file_index_metadata import FileIndexMetadata


def _meta(**over):
    base = {
        "title": "Standup",
        "tag_names": ("a", "b"),
        "upload_time": "2026-01-02T03:04:05",
        "language": "de",
        "content_type": "audio/wav",
        "duration": 12.5,
        "file_size": 99,
        "collection_ids": (4, 5),
        "accessible_user_ids": (1, 2),
        "organization_id": None,
        "availability": "trashed",
    }
    return FileIndexMetadata(**{**base, **over})


def test_it_is_immutable():
    with pytest.raises(dataclasses.FrozenInstanceError):
        _meta().title = "other"


def test_chunk_fields_hand_the_indexer_lists_under_its_parameter_names():
    fields = _meta().chunk_fields()

    assert fields == {
        "title": "Standup",
        "tags": ["a", "b"],
        "upload_time": "2026-01-02T03:04:05",
        "language": "de",
        "content_type": "audio/wav",
        "duration": 12.5,
        "file_size": 99,
        "collection_ids": [4, 5],
        "accessible_user_ids": [1, 2],
        "organization_id": None,
        "availability": "trashed",
    }


def test_plane_metadata_omits_organization_for_a_personal_file():
    fields = _meta().plane_metadata(user_id=7, indexed_at=None, embedding_model=None)

    assert "organization_id" not in fields
    assert fields["user_id"] == 7
    assert fields["availability"] == "trashed"
    assert fields["tags"] == ["a", "b"]
    assert fields["indexed_at"] is None


def test_plane_metadata_carries_the_organization_and_provenance():
    fields = _meta(organization_id=3).plane_metadata(
        user_id=7, indexed_at="2026-02-01T00:00:00+00:00", embedding_model="m-1"
    )

    assert fields["organization_id"] == 3
    assert fields["indexed_at"] == "2026-02-01T00:00:00+00:00"
    assert fields["embedding_model"] == "m-1"


def test_fallback_readers_substitutes_the_owner_only_when_no_reader_resolved():
    empty = _meta(accessible_user_ids=())
    assert empty.plane_metadata(
        user_id=7, indexed_at=None, embedding_model=None, fallback_readers=True
    )["accessible_user_ids"] == [7]
    assert (
        empty.plane_metadata(user_id=7, indexed_at=None, embedding_model=None)[
            "accessible_user_ids"
        ]
        == []
    )
    assert _meta().plane_metadata(
        user_id=7, indexed_at=None, embedding_model=None, fallback_readers=True
    )["accessible_user_ids"] == [1, 2]
