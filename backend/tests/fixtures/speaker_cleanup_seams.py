"""Rows and OpenSearch stand-ins for the speaker-cleanup suites (issue #1214).

``speaker_os_seams`` replaces every OpenSearch seam ``services/speaker_cleanup`` reaches
— voiceprint reads, centroid and profile-embedding writes, the verified erasures, the
reindex dispatch — with recorders, so a test asserts on what was stored and erased and
on the Postgres rows, never on a call sequence. Everything else (the ORM, the cleanup
rules, the endpoints) runs for real against the savepoint-isolated ``db_session``.
Registered in the root conftest's ``pytest_plugins``; the row builders are imported by
the suites directly.
"""

from __future__ import annotations

import uuid as uuid_pkg
from typing import Any

import numpy as np
import pytest

VOICE_A = [1.0, 0.0, 0.0, 0.0]
VOICE_B = [0.0, 1.0, 0.0, 0.0]
VOICE_C = [0.0, 0.0, 1.0, 0.0]


def cosine(u: list[float], v: list[float]) -> float:
    a, b = np.array(u, dtype=np.float64), np.array(v, dtype=np.float64)
    return float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b)))


def make_file(db, user) -> Any:
    from app.core.enums import FileStatus
    from app.models.media import MediaFile

    mf = MediaFile(
        uuid=uuid_pkg.uuid4(),
        filename="x.wav",
        user_id=user.id,
        storage_path=f"user_{user.id}/{uuid_pkg.uuid4().hex}/x.wav",
        file_size=10,
        content_type="audio/wav",
        status=FileStatus.COMPLETED,
    )
    db.add(mf)
    db.flush()
    return mf


def make_speaker(db, user, media_file, name: str = "SPEAKER_00", **kw: Any) -> Any:
    from app.models.speaker import Speaker

    sp = Speaker(
        uuid=uuid_pkg.uuid4(), name=name, user_id=user.id, media_file_id=media_file.id, **kw
    )
    db.add(sp)
    db.flush()
    return sp


def make_cluster(db, user, *speakers: Any, promoted_to: int | None = None, label="c") -> Any:
    """A committed cluster; both membership records (rows and ``cluster_id``) are set."""
    from app.models.speaker import SpeakerCluster
    from app.models.speaker import SpeakerClusterMember

    cl = SpeakerCluster(
        uuid=uuid_pkg.uuid4(),
        user_id=user.id,
        label=label,
        member_count=len(speakers),
        promoted_to_profile_id=promoted_to,
    )
    db.add(cl)
    db.flush()
    for sp in speakers:
        db.add(SpeakerClusterMember(cluster_id=cl.id, speaker_id=sp.id, confidence=0.9))
        sp.cluster_id = cl.id
    db.commit()
    return cl


def make_profile(db, user, name: str = "P") -> Any:
    from app.models.speaker import SpeakerProfile

    profile = SpeakerProfile(uuid=uuid_pkg.uuid4(), user_id=user.id, name=name)
    db.add(profile)
    db.flush()
    return profile


def make_pair(db, user, seams: dict[str, Any]) -> tuple[Any, Any, Any, Any, Any]:
    """Two files, one speaker each (voiceprints A and B), and one cluster over both."""
    fa, fb = make_file(db, user), make_file(db, user)
    sa, sb = make_speaker(db, user, fa), make_speaker(db, user, fb)
    seams["voiceprints"].update({str(sa.uuid): VOICE_A, str(sb.uuid): VOICE_B})
    return fa, fb, sa, sb, make_cluster(db, user, sa, sb)


@pytest.fixture
def speaker_os_seams(monkeypatch) -> dict[str, Any]:
    """Every OpenSearch seam the speaker cleanup touches, recording what it was asked to do.

    Knobs: ``store_ok`` / ``profile_store_ok`` make the centroid / profile write refuse;
    ``erase_error`` makes every erasure report a failure through the cleanup's own
    ``fail`` callback, the way the real survivor counts do.
    """
    from app.services.privacy import opensearch_erasure as ose

    rec: dict[str, Any] = {
        "voiceprints": {},
        "clusters": {},
        "profiles": {},
        "erased_speakers": [],
        "erased_clusters": [],
        "erased_profiles": [],
        "reindexed": [],
        "store_ok": True,
        "profile_store_ok": True,
        "erase_error": None,
    }

    def get(speaker_uuid, strict=False):
        return rec["voiceprints"].get(str(speaker_uuid))

    monkeypatch.setattr("app.services.opensearch_service.get_speaker_embedding", get)
    monkeypatch.setattr(
        "app.services.speakers.profile_embedding_service.get_speaker_embedding", get
    )

    def store_cluster(cluster_uuid, user_id, embedding, **kwargs):
        if rec["store_ok"]:
            rec["clusters"][str(cluster_uuid)] = list(embedding)
        return rec["store_ok"]

    monkeypatch.setattr("app.services.opensearch_service.store_cluster_embedding", store_cluster)

    def store_profile(*, profile_uuid, embedding, **kwargs):
        if rec["profile_store_ok"]:
            rec["profiles"][str(profile_uuid)] = list(embedding)
        return rec["profile_store_ok"]

    monkeypatch.setattr("app.services.opensearch_service.store_profile_embedding", store_profile)
    monkeypatch.setattr("app.services.opensearch_service.remove_profile_embedding", lambda u: True)

    def eraser(kind: str, store: str):
        def erase(uuids, fail):
            rec[f"erased_{kind}"].extend(str(u) for u in uuids)
            for u in uuids:
                rec[store].pop(str(u), None)
            if uuids and rec["erase_error"]:
                fail(kind, rec["erase_error"])

        return erase

    monkeypatch.setattr(ose, "_erase_speaker_docs", eraser("speakers", "voiceprints"))
    monkeypatch.setattr(ose, "_erase_cluster_docs", eraser("clusters", "clusters"))
    monkeypatch.setattr(ose, "_erase_profile_docs", eraser("profiles", "profiles"))

    from app.services.search.reindex_dispatch import ReindexDispatch

    rec["reindex_outcome"] = ReindexDispatch.QUEUED

    def queue_reindex(*, file_id, file_uuid, user_id, priority=None, db=None):
        rec["reindexed"].append(int(file_id))
        return rec["reindex_outcome"]

    def reindex(*, file_id, file_uuid, user_id, priority=None, db=None):
        return queue_reindex(file_id=file_id, file_uuid=file_uuid, user_id=user_id) is (
            ReindexDispatch.QUEUED
        )

    monkeypatch.setattr(
        "app.services.search.reindex_dispatch.queue_transcript_reindex", queue_reindex
    )
    monkeypatch.setattr("app.services.search.reindex_dispatch.dispatch_transcript_reindex", reindex)

    # The relabelled speakers' own documents (#1233): recorded, keyed by speaker uuid.
    rec["doc_profiles"] = {}
    rec["doc_names"] = {}

    def doc_profile(*, speaker_uuid, profile_id, profile_uuid, verified=False, display_name=None):
        rec["doc_profiles"][str(speaker_uuid)] = profile_id
        return {"result": "updated"}

    def doc_name(speaker_uuid, display_name):
        rec["doc_names"][str(speaker_uuid)] = display_name
        return {"result": "updated"}

    monkeypatch.setattr("app.services.opensearch_service.update_speaker_profile", doc_profile)
    monkeypatch.setattr("app.services.opensearch_service.update_speaker_display_name", doc_name)
    return rec


RENAME_DELAY = "app.tasks.search.rename_propagation_task.propagate_speaker_rename.delay"


def auto_accept_match(db, user, speaker, match: dict[str, Any]) -> None:
    """Run the real upload-time matcher with ``match`` as the one result for ``speaker``."""
    from unittest.mock import patch

    from app.services.speaker_matching.speaker_matching_service import SpeakerMatchingService

    service = SpeakerMatchingService(db)
    with (
        patch("app.services.speaker_matching.match_handling.add_speaker_embedding"),
        patch("app.services.speaker_matching.match_handling.update_speaker_profile", create=True),
        patch.object(SpeakerMatchingService, "find_and_store_speaker_matches"),
        patch.object(SpeakerMatchingService, "_propagate_profile_assignment"),
        patch.object(SpeakerMatchingService, "match_speaker_to_known_speakers", return_value=match),
        patch(RENAME_DELAY),
    ):
        service.process_speaker_embeddings_native(
            media_file_id=int(speaker.media_file_id),
            user_id=int(user.id),
            native_embeddings={int(speaker.id): np.ones(256, dtype=np.float32) / 16.0},
        )


def propagate_onto_typed_name(db, user, seams) -> tuple[Any, Any, Any]:
    """Propagate a profile link from one speaker onto a look-alike whose name a person typed.

    Returns ``(profile, seen, named)``: the profile linked, the speaker it came from and the
    speaker it was propagated onto.
    """
    from unittest.mock import patch

    from app.services.speaker_matching.speaker_matching_service import SpeakerMatchingService

    profile = make_profile(db, user, "Alice")
    seen = make_speaker(db, user, make_file(db, user))
    named = make_speaker(
        db, user, make_file(db, user), display_name="Alice", identity_source="human"
    )
    db.commit()
    seams["voiceprints"].update({str(seen.uuid): VOICE_A, str(named.uuid): VOICE_A})
    service = SpeakerMatchingService(db)

    with patch.object(
        service, "_get_speaker_embedding_for_propagation", return_value=(VOICE_A, "x")
    ):
        service._propagate_profile_assignment(int(seen.id), int(profile.id), int(user.id))
    return profile, seen, named


def labelled_and_unlabelled(db, user, seams) -> tuple[Any, Any, Any]:
    """A person-labelled speaker and a look-alike with no name, on separate recordings.

    Returns ``(profile, labelled, other)``, ready for ``trigger_retroactive_matching``.
    """
    profile = make_profile(db, user, "Alice")
    labelled = make_speaker(
        db,
        user,
        make_file(db, user),
        display_name="Alice",
        profile_id=profile.id,
        verified=True,
        identity_source="human",
    )
    other = make_speaker(db, user, make_file(db, user))
    seams["voiceprints"].update({str(labelled.uuid): VOICE_A, str(other.uuid): VOICE_A})
    db.commit()
    return profile, labelled, other


def plain_headers(user_token_headers: dict) -> dict:
    """The auth headers without the ``_``-prefixed notes the shared fixtures carry for tests."""
    return {k: v for k, v in user_token_headers.items() if not k.startswith("_")}


def promoted_trio(db, user, seams, name: str = "Dana") -> tuple[Any, Any, list[Any]]:
    """Three speakers linked to a profile called ``name`` and grouped in its promoted cluster.

    Returns ``(profile, cluster, speakers)``; the speakers carry voices A, B and C.
    """
    profile = make_profile(db, user, name)
    speakers = []
    for voice in (VOICE_A, VOICE_B, VOICE_C):
        sp = make_speaker(db, user, make_file(db, user))
        sp.profile_id, sp.display_name, sp.verified = profile.id, name, True
        seams["voiceprints"][str(sp.uuid)] = voice
        speakers.append(sp)
    cluster = make_cluster(db, user, *speakers, promoted_to=profile.id, label=name)
    return profile, cluster, speakers


def promoted_cluster_with_a_joiner_and_a_loose_merge(
    db, user, seams
) -> tuple[Any, Any, Any, Any, Any, Any]:
    """A profile with a promoted cluster, one speaker to join it and one loose cluster to merge in.

    Returns ``(profile, member, joiner, merged, promoted, loose)``; every speaker carries voice A.
    """
    profile = make_profile(db, user, "Alice")
    member = make_speaker(db, user, make_file(db, user))
    joiner = make_speaker(db, user, make_file(db, user))
    merged = make_speaker(db, user, make_file(db, user))
    for speaker in (member, joiner, merged):
        seams["voiceprints"][str(speaker.uuid)] = VOICE_A
    promoted = make_cluster(db, user, member, promoted_to=profile.id, label="Alice")
    loose = make_cluster(db, user, merged, label="loose")
    seams["clusters"][str(promoted.uuid)] = VOICE_A
    return profile, member, joiner, merged, promoted, loose


def is_blacklisted(db, speaker_id: int, profile_id: int) -> bool:
    """Whether exactly one blacklist row bars ``speaker_id`` from ``profile_id``."""
    from app.models.speaker import SpeakerProfileBlacklist

    count: int = (
        db.query(SpeakerProfileBlacklist)
        .filter(
            SpeakerProfileBlacklist.speaker_id == speaker_id,
            SpeakerProfileBlacklist.profile_id == profile_id,
        )
        .count()
    )
    return count == 1
