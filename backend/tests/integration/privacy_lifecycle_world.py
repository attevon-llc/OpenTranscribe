"""A committed profile with voiceprints in every store, for the #1132 lifecycle tests (live stack).

Built on the erasure-receipt world (real Postgres rows, MinIO objects, OpenSearch documents): the
subject owns two recordings with one speaker each, and a profile whose speakers are linked to it.
The profile has an averaged embedding document (``profile_<uuid>``) and an avatar object. The
probes share no code with what they check: a direct ``_count`` and a direct ``stat_object``.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models.speaker import SpeakerProfile
from app.models.user import User
from tests.integration.erasure_receipt_world import SPEAKER_INDEX
from tests.integration.erasure_receipt_world import World
from tests.integration.erasure_receipt_world import build_world
from tests.integration.erasure_receipt_world import cleanup

# Every lifecycle test needs the live stores and shares the erasure world's xdist group.
LIVE_STORE_MARKS = [
    pytest.mark.integration,
    pytest.mark.xdist_group("erasure_receipt_e2e"),
    pytest.mark.skipif(
        os.environ.get("SKIP_S3") == "True" or os.environ.get("SKIP_OPENSEARCH") == "True",
        reason="needs the live MinIO and OpenSearch",
    ),
]


@dataclass
class Lifecycle:
    world: World
    profile_id: int
    profile_uuid: str
    speaker_ids: list[int]


def seed(label: str = "plc") -> Lifecycle:
    """The erasure world plus: speakers linked to the profile, and the profile's embedding doc."""
    from app.db.base import SessionLocal
    from app.models.speaker import Speaker
    from app.models.speaker import SpeakerProfile
    from app.services.opensearch_service import get_opensearch_client

    world = build_world(label, files=2)
    db = SessionLocal()
    try:
        profile = db.query(SpeakerProfile).filter(SpeakerProfile.uuid == world.profile_uuid).one()
        speakers = db.query(Speaker).filter(Speaker.uuid.in_(world.speaker_uuids)).all()
        for speaker in speakers:
            speaker.profile_id = profile.id
            speaker.identity_source = "human"  # a person's own link: a purge never reverts it
        profile.embedding_count = len(speakers)
        db.commit()
        out = Lifecycle(world, int(profile.id), str(profile.uuid), [int(s.id) for s in speakers])
    finally:
        db.close()
    client = get_opensearch_client()
    assert client is not None
    client.index(
        index=SPEAKER_INDEX,
        id=f"profile_{world.profile_uuid}",
        body={"user_id": world.user_id, "document_type": "profile"},
    )
    client.indices.refresh(index="_all")
    return out


def doc_ids(life: Lifecycle) -> list[str]:
    """Every speaker-index document id the subject's profile has: its own and its speakers'."""
    return [*life.world.speaker_uuids, f"profile_{life.profile_uuid}"]


def count_docs(ids: list[str]) -> int:
    """How many of ``ids`` exist, by a direct count (not the code under test)."""
    from app.services.opensearch_service import get_opensearch_client

    client = get_opensearch_client()
    assert client is not None
    client.indices.refresh(index="_all")
    return int(
        client.count(index=f"{SPEAKER_INDEX}*", body={"query": {"ids": {"values": ids}}})["count"]
    )


def avatar_exists(key: str) -> bool:
    from app.core.config import settings
    from app.services.minio_service import minio_client

    try:
        minio_client.stat_object(settings.MEDIA_BUCKET_NAME, key)
        return True
    except Exception:
        return False


def run_queued_purge(queued: list[dict[str, Any]], *, passes: int = 2):
    """Run the purge a route or the sweep queued, for real, as the task would (both passes)."""
    from app.db.base import SessionLocal
    from app.services.privacy import purge

    (kwargs,) = queued
    scope = purge.PurgeScope.from_payload(kwargs["scope"])
    result = None
    for _ in range(passes):
        result = purge.run_purge_pass(scope, kwargs["targets"], session_factory=SessionLocal)
    assert result is not None
    return result


def capture_purges(monkeypatch) -> list[dict[str, Any]]:
    """Stand in for the broker: record what would be queued."""
    from app.services.live import voiceprint_events
    from app.tasks.privacy_purge_task import privacy_purge_task

    queued: list[dict[str, Any]] = []
    monkeypatch.setattr(
        privacy_purge_task,
        "apply_async",
        lambda args=None, kwargs=None, **options: queued.append(kwargs or {}),
    )
    monkeypatch.setattr(voiceprint_events, "publish_scope_changed", lambda **kw: True)
    return queued


def cleanup_all(life: Lifecycle, extra: Callable[[], None] | None = None) -> None:
    """Remove the world and the consent records (the guard keeps them until ``retain_until``)."""
    from app.db.base import SessionLocal

    if extra:
        with contextlib.suppress(Exception):
            extra()
    db = SessionLocal()
    try:
        db.execute(
            text(
                "UPDATE voiceprint_consent_record SET retain_until = now() - interval '1 day' "
                "WHERE subject_uuid = CAST(:u AS uuid)"
            ),
            {"u": life.profile_uuid},
        )
        db.execute(text("SET LOCAL opentranscribe.consent_retention_sweep = 'on'"))
        db.execute(
            text("DELETE FROM voiceprint_consent_record WHERE subject_uuid = CAST(:u AS uuid)"),
            {"u": life.profile_uuid},
        )
        db.commit()
    except Exception:  # cleanup must not mask the test's own failure
        db.rollback()
    finally:
        db.close()
    cleanup(life.world)


def profile_and_actor(db: Session, life: Lifecycle) -> tuple[SpeakerProfile, User]:
    """The seeded profile and its owner, loaded in ``db``."""
    profile = db.query(SpeakerProfile).filter(SpeakerProfile.id == life.profile_id).one()
    actor = db.get(User, life.world.user_id)
    assert actor is not None
    return profile, actor
