"""Queue routing for ``POST /api/speaker-clusters/recluster`` (issue #1083).

The engine computes the clusters (``Embed.Cluster``), so the re-cluster task holds no GPU at
any library size: it is always published to ``cpu``, which every deployment staffs. Before
the engine, a size threshold sent large libraries to the ``gpu`` queue; publishing to ``gpu``
now would only wait for (or cold-start) a GPU worker that does nothing for it.

The task itself is mocked, so no broker is touched; the test asserts on the ``queue=`` kwarg.
"""

from __future__ import annotations

import uuid
from unittest.mock import MagicMock

import pytest
from fastapi import status

from app.core import queues
from app.core.celery_routing import TASK_ROUTES
from app.core.config import settings
from app.models.media import MediaFile
from app.models.speaker import Speaker

URL = "/api/speaker-clusters/recluster"


def _add_unlabeled_speakers(db_session, owner, count: int) -> None:
    mf = MediaFile(
        user_id=owner.id,
        filename="recluster-routing.wav",
        storage_path=f"test/{uuid.uuid4().hex}.wav",
        file_size=1024,
        content_type="audio/wav",
        status="completed",
    )
    db_session.add(mf)
    db_session.commit()
    db_session.refresh(mf)
    for i in range(count):
        db_session.add(Speaker(user_id=owner.id, media_file_id=mf.id, name=f"SPEAKER_{i:02d}"))
    db_session.commit()


@pytest.fixture
def mock_recluster_task(monkeypatch):
    from app.tasks.clustering import speaker_clustering

    task = MagicMock()
    task.apply_async.return_value = MagicMock(id="task-1")
    monkeypatch.setattr(speaker_clustering, "recluster_all_speakers", task)
    return task


@pytest.mark.parametrize("mode", ["full", "lite"])
def test_recluster_is_published_to_cpu_whatever_the_library_size(
    client, user_token_headers, db_session, normal_user, mock_recluster_task, monkeypatch, mode
):
    monkeypatch.setattr(settings, "DEPLOYMENT_MODE", mode)
    _add_unlabeled_speakers(db_session, normal_user, 600)

    resp = client.post(URL, headers=user_token_headers, json={})

    assert resp.status_code == status.HTTP_200_OK, resp.json()
    assert not mock_recluster_task.delay.called, "recluster must be published with a queue"
    assert mock_recluster_task.apply_async.call_count == 1
    assert mock_recluster_task.apply_async.call_args.kwargs["queue"] == queues.CeleryQueues.CPU


def test_the_static_route_of_the_recluster_task_is_cpu():
    assert TASK_ROUTES["speaker.recluster_all"] == {"queue": queues.CeleryQueues.CPU}
