"""Seed a synthetic, fully-processed media file into EVERY store a real one occupies.

Used by ``test_deletion_residue_live.py``. Nothing here runs a GPU: the transcript is
written straight to Postgres, and every OpenSearch plane is then built by the REAL
indexing task body (``index_transcript_search_task.apply``), which is what a completed
transcription runs. That is deliberate — a residue test whose fixtures hand-wrote the
index documents would only prove that the delete removes documents shaped like the
fixture's guess, not the ones production writes.

Everything is COMMITTED (no savepoint): the delete under test runs in another session —
or another process, for the live leg — and must see these rows. The caller owns cleanup;
``deletion_residue.teardown_seed`` removes whatever the delete did not, and is safe to
run twice.

Names carry ``DELRES_PREFIX`` + a uuid suffix so ``scripts/dev/cleanup-test-data.py`` can
sweep a run that died before its teardown, and throwaway users carry
``DELRES_USER_PREFIX`` (registered in ``scripts/dev/cleanup-test-users.py``).
"""

from __future__ import annotations

import io
import json
import uuid as uuid_pkg
from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import field
from datetime import UTC
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

DELRES_PREFIX = "e2e-delres-"
DELRES_USER_PREFIX = "delres-e2e-"

# Long, sentence-shaped turns: the extractive digest builder skips sentences too short to
# summarise, and a file with no digest would leave the digest plane untested.
_SCRIPT = [
    ("SPEAKER_00", "We reviewed the quarterly budget for the regional warehouse expansion today."),
    ("SPEAKER_01", "The contractor estimate came in eighteen percent above the approved ceiling."),
    ("SPEAKER_00", "Procurement will renegotiate the steel order before the end of the month."),
    ("SPEAKER_01", "If the steel price holds, the loading dock can still open in early spring."),
    ("SPEAKER_00", "Finance asked for a revised cash flow forecast covering the next two years."),
    ("SPEAKER_01", "Operations will hire two additional shift supervisors once the dock opens."),
    ("SPEAKER_00", "The safety audit flagged the north stairwell lighting as the top priority."),
    ("SPEAKER_01", "Maintenance already ordered replacement fixtures and expects them Thursday."),
]

_SUMMARY = {
    "bluf": "The warehouse expansion is over budget and steel will be renegotiated.",
    "major_topics": [
        {
            "topic": "Budget",
            "key_points": ["Contractor estimate is eighteen percent above the ceiling."],
        }
    ],
}


@dataclass
class SeededFile:
    """Identifiers of everything :func:`seed_complete_file` wrote, for scan and teardown."""

    owner_id: int
    file_id: int
    file_uuid: str
    filename: str
    tag: str
    speaker_ids: list[int] = field(default_factory=list)
    speaker_uuids: list[str] = field(default_factory=list)
    cluster_id: int | None = None
    cluster_uuid: str | None = None
    # Clusters this file's teardown must also remove: shared clusters seeded by
    # ``seed_shared_cluster`` that outlive a sibling file's deletion on purpose.
    extra_cluster_ids: list[int] = field(default_factory=list)
    extra_cluster_uuids: list[str] = field(default_factory=list)
    profile_id: int | None = None
    profile_uuid: str | None = None
    tag_id: int | None = None
    collection_id: int | None = None
    watch_source_id: int | None = None
    usage_event_id: str | None = None
    # Records that outlive or sit beside the file rather than depending on it: the released
    # platform hold behind ``content_hold_file``, and the takedown notice behind
    # ``takedown_notice_file``. The delete leaves them; teardown removes them.
    content_hold_id: int | None = None
    takedown_notice_id: int | None = None
    takedown_link_id: int | None = None
    # The owner's conversation whose answer drew on the file (``chat_message_source``, v474).
    # The source row goes NULL with the file; the conversation is the owner's and outlives it.
    chat_conversation_id: int | None = None
    # The uploader's consent record for the file (v498). It outlives the file by design (its key
    # goes NULL and the row is pseudonymised); teardown removes it.
    consent_record_uuid: str | None = None
    # The 'complete' voiceprint-upgrade run the per-speaker item hangs off. Not personal data and
    # not the file's, so the delete leaves it; teardown removes it, or every seeded file would
    # leave one more completed run on the shared stack (which reads as "the upgrade already ran").
    upgrade_run_id: int | None = None
    objects: list[tuple[str, str]] = field(default_factory=list)  # (bucket, key)
    redis_keys: list[tuple[int, str]] = field(default_factory=list)  # (db, key)


@dataclass
class SharedCluster:
    """A cluster holding one speaker from each of two seeded files, and its centroid."""

    cluster_id: int
    cluster_uuid: str
    # speaker uuid -> the voiceprint stored for it in OpenSearch
    voiceprints: dict[str, list[float]]


@dataclass
class SeededChat:
    """A conversation whose stored citations quote one or more seeded files."""

    conversation_id: int
    message_id: int
    foreign_uuid: str  # a citation that does NOT belong to any seeded file
    project_id: int  # a project pinning the same files, so its scope names them too


def new_tag() -> str:
    """An 8-hex uniquifier, the shape the cleanup scripts' regexes require."""
    return uuid_pkg.uuid4().hex[:8]


def create_throwaway_user(
    db: Session, *, role: str = "user", password: str | None = None
) -> tuple[int, str, str]:
    """Commit a throwaway local account. Returns ``(id, uuid, email)``.

    ``password`` lets a test log in as the account; left unset, nobody can.
    """
    from app.core.security import get_password_hash
    from app.models.user import User

    email = f"{DELRES_USER_PREFIX}{new_tag()}@example.com"
    user = User(
        email=email,
        full_name="Deletion residue subject",
        hashed_password=get_password_hash(password or uuid_pkg.uuid4().hex),
        is_active=True,
        is_superuser=False,
        role=role,
        auth_type="local",
    )
    db.add(user)
    db.commit()
    return int(user.id), str(user.uuid), email


def redis_client(db: int) -> Any:
    """A client for the stack's Redis, credentials from the environment."""
    import os

    import redis

    from tests.fixtures.stack_preflight import stack_port

    return redis.Redis(
        host=os.environ.get("REDIS_HOST", "localhost"),
        port=int(stack_port("REDIS_PORT") or 0),
        password=os.environ.get("REDIS_PASSWORD") or None,
        db=db,
        decode_responses=True,
        socket_timeout=5,
    )


def _put(bucket: str, key: str, payload: bytes, content_type: str) -> None:
    from app.services.storage.client import minio_client

    if not minio_client.bucket_exists(bucket):
        raise RuntimeError(f"bucket {bucket!r} is missing on the target MinIO")
    minio_client.put_object(bucket, key, io.BytesIO(payload), len(payload), content_type)


def speaker_dimension() -> int:
    """The active speaker index's vector width, read from its mapping (v3 512 / v4 256)."""
    from app.services.opensearch_service import get_opensearch_client
    from app.services.opensearch_service.aliases import get_active_speaker_index

    client = get_opensearch_client()
    assert client is not None, "SKIP_OPENSEARCH said a cluster was reachable but it is not"
    index = get_active_speaker_index()
    mapping = client.indices.get_mapping(index=index)
    props = next(iter(mapping.values()))["mappings"]["properties"]
    return int(props["embedding"]["dimension"])


def unit_vector(dim: int, seed: int) -> list[float]:
    raw = [((i * 7919 + seed * 104729) % 997) / 997.0 + 0.01 for i in range(dim)]
    norm = sum(v * v for v in raw) ** 0.5
    return [v / norm for v in raw]


def seed_complete_file(  # one linear recipe; splitting it hides the inventory
    db: Session,
    owner_id: int,
    *,
    register: Callable[[SeededFile], None],
    status: str = "completed",
    with_profile: bool = True,
    voiceprint_offset: int = 0,
) -> SeededFile:
    """Write one completed file into Postgres, OpenSearch, MinIO and Redis.

    Args:
        db: A session bound to the live database. Committed as it goes.
        owner_id: Owning user id.
        register: Called with the :class:`SeededFile` as soon as the file row is
            committed, BEFORE anything else is written, so a seed that fails half-way
            is still torn down. Later steps fill in the same instance.
        status: ``FileStatus`` value to leave the row in. ``pending`` reproduces a file
            that was transcribed and then put back in the queue (retry / reprocess /
            recovery all do this) while every derived copy still exists.
        with_profile: Also create a speaker profile (blacklist target + embedding).
        voiceprint_offset: Shifts the speakers' synthetic voiceprints, so two seeded
            files do not share identical vectors (a centroid over identical members
            equals each member and could not tell the average from one of them).

    Returns:
        A :class:`SeededFile` naming everything written.
    """
    from app.core.config import settings
    from app.core.enums import FileStatus
    from app.models.media import MediaFile
    from app.models.speaker import Speaker
    from app.models.transcript_segment import TranscriptSegment
    from app.services.media.video_processing_service import VideoProcessingService
    from app.services.opensearch_service import add_speaker_embedding
    from app.services.opensearch_service import store_cluster_embedding
    from app.services.opensearch_service import store_profile_embedding

    tag = new_tag()
    filename = f"{DELRES_PREFIX}{tag}.wav"
    media_file = MediaFile(
        uuid=uuid_pkg.uuid4(),
        user_id=owner_id,
        filename=filename,
        title=f"{DELRES_PREFIX}{tag} warehouse review",
        storage_path="pending",
        file_size=4096,
        content_type="audio/wav",
        duration=96.0,
        language="en",
        status=FileStatus.COMPLETED,
        completed_at=datetime.now(UTC),
        summary_data=dict(_SUMMARY),
        waveform_data={"1000": [0.1, 0.4, 0.2]},
    )
    db.add(media_file)
    db.flush()
    fid = int(media_file.id)
    base = f"user_{owner_id}/file_{fid}"
    media_file.storage_path = f"{base}/{filename}"
    media_file.thumbnail_path = f"{base}/thumbnail.webp"
    media_file.playback_path = f"{base}/{filename}.playback.m4a"

    speakers = []
    for label in ("SPEAKER_00", "SPEAKER_01"):
        speaker = Speaker(uuid=uuid_pkg.uuid4(), name=label, user_id=owner_id, media_file_id=fid)
        db.add(speaker)
        speakers.append(speaker)
    db.flush()
    by_label = {s.name: s for s in speakers}
    clock = 0.0
    for label, line in _SCRIPT:
        db.add(
            TranscriptSegment(
                uuid=uuid_pkg.uuid4(),
                media_file_id=fid,
                speaker_id=by_label[label].id,
                start_time=clock,
                end_time=clock + 12.0,
                text=line,
            )
        )
        clock += 12.0
    db.commit()

    seeded = SeededFile(
        owner_id=owner_id,
        file_id=fid,
        file_uuid=str(media_file.uuid),
        filename=filename,
        tag=tag,
        speaker_ids=[int(s.id) for s in speakers],
        speaker_uuids=[str(s.uuid) for s in speakers],
    )
    register(seeded)
    s1, s2 = seeded.speaker_ids

    # Every remaining table with a foreign key into media_file / speaker. The residue
    # test's coverage guard derives that set from pg_constraint and fails if a new
    # table appears that this recipe does not populate.
    rows = db.execute(
        text(
            """
            WITH t AS (INSERT INTO tag (uuid, name, normalized_name, user_id, source)
                       VALUES (gen_random_uuid(), :name, :name, :uid, 'manual') RETURNING id),
                 c AS (INSERT INTO collection (uuid, name, user_id)
                       VALUES (gen_random_uuid(), :name, :uid) RETURNING id),
                 k AS (INSERT INTO speaker_cluster (uuid, user_id, label, member_count,
                                                    representative_speaker_id)
                       VALUES (gen_random_uuid(), :uid, :name, 2, :s1) RETURNING id, uuid),
                 w AS (INSERT INTO watch_source (uuid, name, source_type, is_enabled,
                                                 local_path, delete_after_import, s3_use_ssl,
                                                 smb_port, user_id, polling_interval_minutes,
                                                 use_fs_events, recursive, auto_transcribe,
                                                 multipart_enabled, multipart_regex,
                                                 multipart_time_window_hours,
                                                 multipart_wait_scans,
                                                 upload_stitched_to_source,
                                                 last_scan_files_found,
                                                 last_scan_files_imported,
                                                 last_scan_files_skipped,
                                                 total_files_imported)
                       VALUES (gen_random_uuid(), :name, 'local', false, '/nonexistent',
                               false, true, 445, :uid, 60, false, false, false, false, '',
                               1, 1, false, 0, 0, 0, 0) RETURNING id)
            SELECT (SELECT id FROM t), (SELECT id FROM c), (SELECT id FROM k),
                   (SELECT uuid FROM k), (SELECT id FROM w)
            """
        ),
        {"name": f"{DELRES_PREFIX}{tag}", "uid": owner_id, "s1": s1},
    ).one()
    seeded.tag_id, seeded.collection_id, seeded.cluster_id = (
        int(rows[0]),
        int(rows[1]),
        int(rows[2]),
    )
    seeded.cluster_uuid, seeded.watch_source_id = str(rows[3]), int(rows[4])

    if with_profile:
        prof = db.execute(
            text(
                "INSERT INTO speaker_profile (uuid, user_id, name) "
                "VALUES (gen_random_uuid(), :uid, :name) RETURNING id, uuid"
            ),
            {"uid": owner_id, "name": f"{DELRES_PREFIX}{tag}"},
        ).one()
        seeded.profile_id, seeded.profile_uuid = int(prof[0]), str(prof[1])

    params = {
        "fid": fid,
        "uid": owner_id,
        "s1": s1,
        "s2": s2,
        "tag_id": seeded.tag_id,
        "col": seeded.collection_id,
        "cl": seeded.cluster_id,
        "ws": seeded.watch_source_id,
        "fname": filename,
        "task": f"{DELRES_PREFIX}{tag}",
    }
    db.execute(text("INSERT INTO file_tag (media_file_id, tag_id) VALUES (:fid, :tag_id)"), params)
    db.execute(
        text(
            "INSERT INTO collection_member (uuid, collection_id, media_file_id) "
            "VALUES (gen_random_uuid(), :col, :fid)"
        ),
        params,
    )
    db.execute(
        text(
            "INSERT INTO comment (uuid, media_file_id, user_id, text) "
            "VALUES (gen_random_uuid(), :fid, :uid, 'Check the steel quote.')"
        ),
        params,
    )
    db.execute(
        text(
            "INSERT INTO analytics (uuid, media_file_id, overall_analytics) "
            "VALUES (gen_random_uuid(), :fid, '{\"talk_time\": {}}')"
        ),
        params,
    )
    db.execute(
        text(
            "INSERT INTO topic_suggestion (uuid, media_file_id, user_id, status) "
            "VALUES (gen_random_uuid(), :fid, :uid, 'pending')"
        ),
        params,
    )
    db.execute(
        text(
            "INSERT INTO file_pipeline_timing (task_id, file_id, user_id, created_at) "
            "VALUES (:task, :fid, :uid, now())"
        ),
        params,
    )
    db.execute(
        text(
            "INSERT INTO pipeline_stage_record (uuid, task_id, file_id, stage, source, "
            "started_at, duration_ms, outcome) "
            "VALUES (gen_random_uuid(), :task, :fid, 'asr', 'python', now(), 1000, 'success')"
        ),
        params,
    )
    seed_live_session(db, fid, owner_id)
    db.execute(
        text(
            "INSERT INTO speaker_match (uuid, speaker1_id, speaker2_id, confidence) "
            "VALUES (gen_random_uuid(), :s1, :s2, 0.42)"
        ),
        params,
    )
    db.execute(
        text(
            "INSERT INTO speaker_cannot_link (speaker_id, cannot_link_speaker_id) VALUES (:s1, :s2)"
        ),
        params,
    )
    for sid in (s1, s2):
        db.execute(
            text(
                "INSERT INTO speaker_cluster_member (uuid, cluster_id, speaker_id) "
                "VALUES (gen_random_uuid(), :cl, :sid)"
            ),
            {**params, "sid": sid},
        )
    if seeded.profile_id is not None:
        db.execute(
            text(
                "INSERT INTO speaker_profile_blacklist (speaker_id, profile_id) VALUES (:s1, :pid)"
            ),
            {**params, "pid": seeded.profile_id},
        )
    # Corrections waiting for a re-run of this file (issue #1233). The table allows exactly
    # one target per row, so two rows are needed to populate both foreign keys: one naming
    # a profile (when there is one) and one naming the other speaker as a cannot-link.
    if seeded.profile_id is not None:
        db.execute(
            text(
                "INSERT INTO speaker_correction_carryover "
                "(media_file_id, profile_id, spans) VALUES (:fid, :pid, '[[0, 1]]'::jsonb)"
            ),
            {**params, "pid": seeded.profile_id},
        )
    db.execute(
        text(
            "INSERT INTO speaker_correction_carryover "
            "(media_file_id, cannot_link_speaker_id, spans) VALUES (:fid, :s2, '[[2, 3]]'::jsonb)"
        ),
        params,
    )
    db.execute(
        text(
            "INSERT INTO watch_source_file (uuid, watch_source_id, remote_path, filename, "
            "media_file_id, status, retry_count) "
            "VALUES (gen_random_uuid(), :ws, '/nonexistent/x.wav', :fname, :fid, 'imported', 0)"
        ),
        params,
    )
    # The owner hid the file from their own gallery (v465): a per-user view preference
    # that must go with the file.
    db.execute(
        text("INSERT INTO user_hidden_media (user_id, media_file_id) VALUES (:uid, :fid)"),
        params,
    )
    # One identity-history row per speaker (v462), the shape a user rename records. The
    # table is append-only: its guard lets a row go only with its speaker's cascade, so
    # this also proves the file delete takes that path rather than a refused direct DELETE.
    for sid, label in ((s1, "SPEAKER_00"), (s2, "SPEAKER_01")):
        db.execute(
            text(
                "INSERT INTO speaker_identity_event (uuid, speaker_id, kind, actor_kind, "
                "actor_user_id, origin, before_value, after_value) "
                "VALUES (gen_random_uuid(), :sid, 'rename', 'user', :uid, 'manual', "
                "CAST(:before AS jsonb), CAST(:after AS jsonb))"
            ),
            {
                **params,
                "sid": sid,
                "before": json.dumps({"name": label}),
                "after": json.dumps({"name": f"{DELRES_PREFIX}{tag}-{label}"}),
            },
        )
    # The voiceprint upgrade's per-speaker item and a review of the first speaker (v479): both
    # leave with the speaker and the file by ON DELETE CASCADE. The run is 'complete', so it never
    # collides with the one-open-run index, and it is not personal data (the delete leaves it;
    # teardown removes it).
    seeded.upgrade_run_id = int(
        db.execute(
            text(
                "WITH r AS (INSERT INTO voiceprint_upgrade_run (uuid, state, phase, legacy_kind, "
                "source_index) VALUES (gen_random_uuid(), 'complete', 'finish', 'v4', "
                "'speakers_v4') RETURNING id), "
                "i AS (INSERT INTO voiceprint_upgrade_item (run_id, speaker_id, media_file_id, "
                "phase, file_order, status) SELECT r.id, :s1, :fid, 1, -CAST(:fid AS bigint), "
                "'done' FROM r) "
                "SELECT id FROM r"
            ),
            params,
        ).scalar_one()
    )
    # The uploader's voiceprint consent for the recording (v498). The record is evidence and
    # outlives the file: media_file_id is ON DELETE SET NULL and the table's guard pseudonymises
    # the row as it goes, so the residue scan proves no key still points at the deleted file.
    seeded.consent_record_uuid = str(
        db.execute(
            text(
                "INSERT INTO voiceprint_consent_record (uuid, subject_kind, media_file_id, "
                "subject_uuid, action, purpose, lawful_basis, method, notice_key, "
                "notice_version, notice_sha256, recorded_by_user_id) "
                "SELECT gen_random_uuid(), 'file', m.id, m.uuid, 'grant', 'voiceprint_create', "
                "'consent', 'uploader_statement', 'voiceprint-upload-statement', '1', "
                "repeat('a', 64), :uid FROM media_file m WHERE m.id = :fid RETURNING uuid"
            ),
            params,
        ).scalar_one()
    )
    db.execute(
        text(
            "INSERT INTO speaker_identity_review (uuid, speaker_id, media_file_id, owner_user_id, "
            "reason, confidence) VALUES (gen_random_uuid(), :s1, :fid, :uid, 'low_confidence', 0.4)"
        ),
        params,
    )
    seeded.usage_event_id = str(
        db.execute(
            text(
                "INSERT INTO usage_event (id, user_id, event_type, quantity, file_id) "
                "VALUES (gen_random_uuid(), :uid, 'transcription', 1, :fid) RETURNING id"
            ),
            params,
        ).scalar_one()
    )
    _seed_hold_and_takedown_records(db, seeded)
    seeded.chat_conversation_id = int(
        db.execute(
            text(
                """
                WITH c AS (INSERT INTO chat_conversation (uuid, user_id, title)
                           VALUES (gen_random_uuid(), :uid, :task) RETURNING id),
                     m AS (INSERT INTO chat_message (uuid, conversation_id, role, content)
                           SELECT gen_random_uuid(), c.id, 'assistant', 'Seeded answer.' FROM c
                           RETURNING id),
                     s AS (INSERT INTO chat_message_source (message_id, media_file_id, cited)
                           SELECT m.id, :fid, true FROM m)
                SELECT id FROM c
                """
            ),
            params,
        ).scalar_one()
    )
    db.commit()

    # Object storage: original, thumbnail, playback rendition, and the derived cache —
    # both a known-name key and a policy-specific masked render that only a listing finds.
    media_bucket = settings.MEDIA_BUCKET_NAME
    for key, ctype in (
        (f"{base}/{filename}", "audio/wav"),
        (f"{base}/thumbnail.webp", "image/webp"),
        (f"{base}/{filename}.playback.m4a", "audio/mp4"),
    ):
        _put(media_bucket, key, b"delres", ctype)
        seeded.objects.append((media_bucket, key))
    video = VideoProcessingService.__new__(VideoProcessingService)
    video.cache_bucket = settings.CACHE_BUCKET_NAME
    derived = [VideoProcessingService.derived_cache_keys(video, fid, filename)[0]]
    stem = filename.rsplit(".", 1)[0]
    derived.append(
        f"{VideoProcessingService.DERIVED_CACHE_PREFIX}{fid}_{stem}_with_speakers_r0a1b2c3d.mp4"
    )
    for key in derived:
        _put(settings.CACHE_BUCKET_NAME, key, b"delres", "video/mp4")
        seeded.objects.append((settings.CACHE_BUCKET_NAME, key))

    # OpenSearch: the real indexing task writes the transcript doc and the chunk,
    # digest and summary planes, and creates the Task row and file_facts row on the way.
    from app.tasks.search.search_indexing_task import index_transcript_search_task

    result = index_transcript_search_task.apply(args=(fid, seeded.file_uuid, owner_id)).get()
    if result.get("status") != "success":
        raise RuntimeError(f"seed indexing did not succeed: {result!r}")

    dim = speaker_dimension()
    for n, (sid, suuid) in enumerate(zip(seeded.speaker_ids, seeded.speaker_uuids, strict=True)):
        add_speaker_embedding(
            speaker_id=sid,
            speaker_uuid=suuid,
            user_id=owner_id,
            name=f"SPEAKER_0{n}",
            embedding=unit_vector(dim, n + 1 + voiceprint_offset),
            media_file_id=fid,
        )
    if not store_cluster_embedding(
        seeded.cluster_uuid, owner_id, unit_vector(dim, 9), label=f"{DELRES_PREFIX}{tag}"
    ):
        raise RuntimeError("seed: cluster centroid was not stored")
    if seeded.profile_id is not None and seeded.profile_uuid is not None:
        stored = store_profile_embedding(
            seeded.profile_id,
            seeded.profile_uuid,
            f"{DELRES_PREFIX}{tag}",
            unit_vector(dim, 11),
            1,
            owner_id,
        )
        if not stored:
            raise RuntimeError("seed: profile embedding was not stored")

    # Redis: the owner's file-listing cache (db 1, ``redis_cache_service``), naming the file.
    cache_key = f"cache:files:{owner_id}:{DELRES_PREFIX}{tag}"
    seeded.redis_keys.append((1, cache_key))
    redis_client(1).setex(
        cache_key, 600, json.dumps([{"uuid": seeded.file_uuid, "filename": filename}])
    )

    # Last, because the indexing task's Task-row update re-derives the file's status.
    if status != FileStatus.COMPLETED.value:
        db.execute(
            text("UPDATE media_file SET status = :s WHERE id = :fid"),
            {"s": FileStatus(status).value, "fid": fid},
        )
        db.commit()
    return seeded


def seed_live_session(db: Session, file_id: int, owner_id: int) -> None:
    """A finished live session of the file, with the checkpoint row that depends on it."""
    db.execute(
        text(
            "WITH s AS (INSERT INTO live_session (uuid, media_file_id, user_id, engine_id, state, "
            "language, engine_requested, engine_resolved) "
            "VALUES (gen_random_uuid(), :fid, :uid, 'ot-engine', 'ended', 'en', 'auto', 'parakeet') "
            "RETURNING id) "
            "INSERT INTO live_session_checkpoint (live_session_id, seq, payload) "
            'SELECT id, 1, \'{"duration_s": 1, "segments": []}\'::jsonb FROM s'
        ),
        {"fid": file_id, "uid": owner_id},
    )


def _seed_hold_and_takedown_records(db: Session, seeded: SeededFile) -> None:
    """A released platform hold and a closed takedown notice, both naming the file.

    ``content_hold_file`` cascades with the file and ``takedown_notice_file`` is set null
    (the notice outlives the file as a record), so the two tables take opposite paths on
    delete. The hold is RELEASED because an active hold refuses the delete this fixture
    exists to run, and the notice link is ``released`` with the file's legal hold
    cleared for the same reason.

    No organization is created. The seed commits (the delete runs in another session or
    process), and one committed organization row turns the whole shared database
    multi-tenant for as long as it exists: while this module ran, single-tenant tests in
    other lanes (support access, trash permissions, org-admin GDPR, admin search over
    quarantine) failed. A ``platform`` hold has no organization (``ck_content_hold_authority_org``)
    and the link's organization columns are nullable, as for any personal file.
    """
    tag = seeded.tag
    row = db.execute(
        text(
            """
            WITH h AS (INSERT INTO content_hold (uuid, authority, scope, reason,
                                                 released_at, release_reason)
                       VALUES (gen_random_uuid(), 'platform', 'file',
                               'Seeded for the residue test', now(), 'Seeded release')
                       RETURNING id),
                 hf AS (INSERT INTO content_hold_file (hold_id, media_file_id)
                        SELECT h.id, :fid FROM h),
                 n AS (INSERT INTO takedown_notice (uuid, notice_type, received_at,
                                                    requester_reference, basis,
                                                    recorded_by_authority)
                       VALUES (gen_random_uuid(), 'other', now(), :name,
                               'Seeded for the residue test', 'platform') RETURNING id),
                 l AS (INSERT INTO takedown_notice_file (uuid, notice_id, file_id, file_uuid,
                                                         owner_user_uuid, owner_reason,
                                                         status, quarantined_at, outcome_at)
                       SELECT gen_random_uuid(), n.id, :fid, CAST(:fuuid AS uuid),
                              (SELECT uuid FROM "user" WHERE id = :uid),
                              'Seeded for the residue test', 'released', now(), now()
                       FROM n RETURNING id)
            SELECT (SELECT id FROM h), (SELECT id FROM n), (SELECT id FROM l)
            """
        ),
        {
            "name": f"{DELRES_PREFIX}{tag}",
            "fid": seeded.file_id,
            "fuuid": seeded.file_uuid,
            "uid": seeded.owner_id,
        },
    ).one()
    seeded.content_hold_id = int(row[0])
    seeded.takedown_notice_id, seeded.takedown_link_id = int(row[1]), int(row[2])


def seed_citing_chat(db: Session, owner_id: int, cited: list[SeededFile]) -> SeededChat:
    """A conversation (owned by ``owner_id``) whose persisted citations quote ``cited``.

    A citation stores a verbatim transcript snippet, so it is a copy of the file's text
    living in Postgres with no foreign key back to the file. A second citation naming a
    file that is NOT being deleted proves a scrub removes only the deleted file's entries.

    The answer is linked to the cited files (``chat_message_source``), and the conversation
    and its project pin them as their scope, so a destroy's reach into answers and scopes
    (issue #1213) can be asserted: gone for an erasure, untouched for an ordinary delete.
    """
    foreign_uuid = str(uuid_pkg.uuid4())
    citations: list[dict[str, Any]] = [
        {
            "id": n + 1,
            "kind": "chunk",
            "file_uuid": sf.file_uuid,
            "title": sf.filename,
            "snippet": _SCRIPT[1][1],
        }
        for n, sf in enumerate(cited)
    ]
    citations.append(
        {"id": len(cited) + 1, "kind": "chunk", "file_uuid": foreign_uuid, "snippet": "x"}
    )
    scope = json.dumps({"file_uuids": [sf.file_uuid for sf in cited]})
    row = db.execute(
        text(
            """
            WITH p AS (INSERT INTO chat_project (uuid, user_id, name, scope)
                       VALUES (gen_random_uuid(), :uid, :title, CAST(:scope AS jsonb))
                       RETURNING id),
                 c AS (INSERT INTO chat_conversation (uuid, user_id, title, context, project_id)
                       SELECT gen_random_uuid(), :uid, :title, CAST(:scope AS jsonb), p.id
                       FROM p RETURNING id),
                 m AS (INSERT INTO chat_message (uuid, conversation_id, role, content, citations)
                       SELECT gen_random_uuid(), c.id, 'assistant', 'See [1].',
                              CAST(:cit AS jsonb) FROM c
                       RETURNING conversation_id, id),
                 s AS (INSERT INTO chat_message_source (message_id, media_file_id, cited)
                       SELECT m.id, f, true FROM m, unnest(CAST(:fids AS integer[])) AS f)
            SELECT m.conversation_id, m.id, p.id FROM m, p
            """
        ),
        {
            "uid": owner_id,
            "title": f"{DELRES_PREFIX}{new_tag()}",
            "cit": json.dumps(citations),
            "scope": scope,
            "fids": [sf.file_id for sf in cited],
        },
    ).one()
    db.commit()
    return SeededChat(
        conversation_id=int(row[0]),
        message_id=int(row[1]),
        foreign_uuid=foreign_uuid,
        project_id=int(row[2]),
    )


def seed_shared_cluster(db: Session, a: SeededFile, b: SeededFile) -> SharedCluster:
    """One cluster over ``a``'s and ``b``'s first speakers, centroid = the mean voiceprint.

    The centroid is built exactly as production builds it (L2-normalised equal-weight mean
    of the members' stored voiceprints), so it differs from either member's own voiceprint
    — which is what lets a test tell "still averaged with the deleted file" from "rebuilt
    from the survivor". Registered on ``b`` for teardown, because ``a`` is the file the
    tests delete and ``b`` is the one whose cluster must outlive it.
    """
    import numpy as np

    from app.services.opensearch_service import get_speaker_embedding
    from app.services.opensearch_service import store_cluster_embedding

    assert a.owner_id == b.owner_id, "a cluster never spans owners"
    members = [(a.speaker_ids[0], a.speaker_uuids[0]), (b.speaker_ids[0], b.speaker_uuids[0])]
    voiceprints = {}
    for _sid, suuid in members:
        vector = get_speaker_embedding(suuid)
        assert vector is not None, f"seeded voiceprint for {suuid} is not readable"
        voiceprints[suuid] = vector

    row = db.execute(
        text(
            "INSERT INTO speaker_cluster (uuid, user_id, label, member_count, "
            "representative_speaker_id) VALUES (gen_random_uuid(), :uid, :label, 2, :rep) "
            "RETURNING id, uuid"
        ),
        {"uid": a.owner_id, "label": f"{DELRES_PREFIX}{b.tag}-shared", "rep": members[0][0]},
    ).one()
    cluster = SharedCluster(int(row[0]), str(row[1]), voiceprints)
    b.extra_cluster_ids.append(cluster.cluster_id)
    b.extra_cluster_uuids.append(cluster.cluster_uuid)
    for sid, _suuid in members:
        db.execute(
            text(
                "INSERT INTO speaker_cluster_member (uuid, cluster_id, speaker_id, confidence) "
                "VALUES (gen_random_uuid(), :cl, :sid, 0.9)"
            ),
            {"cl": cluster.cluster_id, "sid": sid},
        )
    db.commit()

    mean = np.mean(np.array(list(voiceprints.values()), dtype=np.float32), axis=0)
    mean = mean / np.linalg.norm(mean)
    if not store_cluster_embedding(
        cluster.cluster_uuid, a.owner_id, mean.tolist(), label=f"{DELRES_PREFIX}{b.tag}-shared"
    ):
        raise RuntimeError("seed: shared cluster centroid was not stored")
    return cluster
