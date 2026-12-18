"""Every writer that rebuilds a voiceprint document keeps the tenant of the file it came from (#1280).

A speaker voiceprint is written as a WHOLE document, so a writer that does not pass the file's
organization produces one that reads as personal. Three things then go wrong at once: the write
backstop judges the wrong scope, the personal-scope purge deletes an organization's voiceprint,
and the organization's own purge (which matches on the stamp) does not find it.

Each writer is driven through the REAL OpenSearch write function against a recording client, so
the assertion is on the document that would have been indexed, never on a call signature. Every
case has its personal-file control: a personal document must carry no ``organization_id`` field
at all (the personal search gate matches on its absence).
"""

from __future__ import annotations

import uuid as uuid_pkg
from contextlib import contextmanager
from typing import Any
from unittest.mock import MagicMock

import pytest

from app.core.embedding_models import PYANNOTE_EMBEDDING_DIMENSION_V4
from app.services.opensearch_service import speaker_write
from app.tasks.speakers import speaker_merge_task

DIM = PYANNOTE_EMBEDDING_DIMENSION_V4


@pytest.fixture
def cluster(monkeypatch):
    """A recording stand-in for the OpenSearch client every write module shares."""
    from app.services.opensearch_service import client as _client

    fake = MagicMock(name="opensearch")
    monkeypatch.setattr(_client, "opensearch_client", fake)
    monkeypatch.setattr(speaker_write, "ensure_indices_exist", lambda *a, **k: None)
    return fake


def _indexed(cluster) -> list[dict[str, Any]]:
    """Every document handed to ``index`` (one speaker write each)."""
    return [call.kwargs["body"] for call in cluster.index.call_args_list]


@contextmanager
def _session_of(db):
    yield db


# --- the speaker merge's averaged voiceprint ----------------------------------------------


@pytest.mark.parametrize("in_org", [True, False])
def test_a_merged_speakers_averaged_voiceprint_keeps_the_files_organization(
    privacy_world, cluster, normal_user, monkeypatch, in_org
):
    from app.services.speakers.speaker_merge_steps import _merge_speaker_embeddings
    from tests.fixtures.speaker_cleanup_seams import make_speaker

    org_id = privacy_world.new_org().id if in_org else None
    target = make_speaker(
        privacy_world.db,
        normal_user,
        privacy_world.new_file(normal_user, org_id),
    )
    privacy_world.db.commit()

    @contextmanager
    def scope():
        yield privacy_world.db

    monkeypatch.setattr(speaker_merge_task, "session_scope", scope)
    monkeypatch.setattr(
        "app.services.opensearch_service.get_speaker_embedding", lambda _uuid: [0.01] * DIM
    )
    monkeypatch.setattr(
        "app.services.opensearch_service.get_speaker_document",
        lambda _uuid: {"embedding": [0.01] * DIM, "segment_count": 1, "merged_from": []},
    )
    plan = speaker_merge_task._load_merge_plan(str(target.uuid))
    assert plan is not None

    _merge_speaker_embeddings(str(uuid_pkg.uuid4()), plan)

    (doc,) = _indexed(cluster)
    assert doc["speaker_uuid"] == str(target.uuid)
    if in_org:
        assert doc["organization_id"] == org_id
    else:
        assert "organization_id" not in doc


# --- the last-resort index rebuild --------------------------------------------------------


def test_the_index_rebuild_carries_each_documents_organization_through(
    db_session, normal_user, monkeypatch
):
    from app.models.media import MediaFile
    from app.models.speaker import Speaker
    from app.models.speaker import SpeakerCluster
    from app.services.opensearch_service import repair

    cl = SpeakerCluster(uuid=uuid_pkg.uuid4(), user_id=normal_user.id, label="r", member_count=1)
    media = MediaFile(
        uuid=uuid_pkg.uuid4(),
        user_id=normal_user.id,
        filename="rebuild-stamp.mp4",
        content_type="video/mp4",
        file_size=1000,
        storage_path=f"rebuild-stamp/{uuid_pkg.uuid4().hex}",
    )
    db_session.add_all([cl, media])
    db_session.flush()
    speaker = Speaker(
        uuid=uuid_pkg.uuid4(),
        name="rebuild-stamp",
        user_id=normal_user.id,
        media_file_id=media.id,
        cluster_id=cl.id,
    )
    db_session.add(speaker)
    db_session.flush()
    speaker_uuid = str(speaker.uuid)

    stored = {
        "speaker_uuid": speaker_uuid,
        "speaker_id": 1,
        "user_id": normal_user.id,
        "name": "spk",
        "organization_id": 77,
        "embedding": [0.1, 0.2],
    }
    page = {"hits": {"hits": [{"_id": speaker_uuid, "sort": ["a"], "_source": stored}]}}
    empty: dict[str, Any] = {"hits": {"hits": []}}
    client = MagicMock()
    client.indices.exists.side_effect = lambda index, **_k: index in ("speakers", "speakers_v4")
    client.search.side_effect = [page, empty, page, empty]
    client.bulk.return_value = {"errors": False}
    client.count.return_value = {"count": 1}
    monkeypatch.setattr("app.services.opensearch_service.client.opensearch_client", client)
    monkeypatch.setattr(repair, "get_speaker_embedding_dimension", lambda: 2)

    result = repair.rebuild_speaker_index(db_session)

    assert result["status"] == "rebuilt"
    # The scan asked for the stamp...
    assert "organization_id" in client.search.call_args_list[0].kwargs["body"]["_source"]
    # ...and the document loaded into the rebuild index still carries it.
    loaded = client.bulk.call_args_list[0].kwargs["body"][1]
    assert loaded["organization_id"] == 77


# --- where the stamp comes from -----------------------------------------------------------


@pytest.mark.parametrize("in_org", [True, False])
def test_a_prepared_file_carries_the_organization_of_its_media_file_row(
    privacy_world, normal_user, monkeypatch, in_org
):
    from app.models.transcript_segment import TranscriptSegment
    from app.tasks.embeddings import migration_pipeline
    from tests.fixtures.speaker_cleanup_seams import make_speaker

    org_id = privacy_world.new_org().id if in_org else None
    media_file = privacy_world.new_file(normal_user, org_id)
    speaker = make_speaker(privacy_world.db, normal_user, media_file)
    privacy_world.db.add(
        TranscriptSegment(
            media_file_id=media_file.id, speaker_id=speaker.id, start_time=0, end_time=5, text="x"
        )
    )
    privacy_world.db.commit()
    monkeypatch.setattr(migration_pipeline, "session_scope", lambda: _session_of(privacy_world.db))
    fake_storage = MagicMock()
    fake_storage.presigned_get_object.return_value = "https://storage.invalid/audio"
    monkeypatch.setattr("app.services.storage.client.minio_client", fake_storage)

    prepared = migration_pipeline.prepare_file(str(media_file.uuid))

    assert prepared is not None
    assert prepared.organization_id == org_id
