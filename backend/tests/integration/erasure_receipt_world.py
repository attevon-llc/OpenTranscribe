"""A committed, fully-indexed subject for the erasure receipt integration tests (issue #1353).

Everything is created for real in Postgres, MinIO and OpenSearch, so the receipt's counts can be
checked against probes that share no code with the measurers. Users and files use the registered ``delres-e2e-`` and ``e2e-delres-`` shapes so a
killed run is findable, and ``World.cleanup`` removes whatever an erasure did not.
"""

from __future__ import annotations

import contextlib
import io
import logging
import uuid as uuid_pkg
from dataclasses import dataclass
from dataclasses import field

from sqlalchemy import text

from tests.fixtures.opensearch_test_index import TEST_INDEX_REQUEST_TIMEOUT_S
from tests.integration.deletion_residue import TeardownIncompleteError
from tests.integration.throwaway_accounts import delete_user_rows
from tests.integration.throwaway_accounts import release_holds_of

logger = logging.getLogger(__name__)

SPEAKER_INDEX = "speakers_v4"


@dataclass
class World:
    user_id: int
    email: str
    org_id: int | None
    file_ids: list[int] = field(default_factory=list)
    file_uuids: list[str] = field(default_factory=list)
    speaker_uuids: list[str] = field(default_factory=list)
    profile_uuid: str = ""
    avatar_key: str = ""
    other_user_id: int = 0
    other_file_id: int = 0
    objects: list[tuple[str, str]] = field(default_factory=list)
    stray_indices: list[str] = field(default_factory=list)


def _db():
    from app.db.base import SessionLocal

    return SessionLocal()


def _put(bucket: str, key: str, world: World) -> None:
    from app.services.storage.client import minio_client

    if not minio_client.bucket_exists(bucket):
        minio_client.make_bucket(bucket)
    minio_client.put_object(bucket, key, io.BytesIO(b"erw"), 3)
    world.objects.append((bucket, key))


def _ensure_chunks_index() -> None:
    from app.core.config import settings
    from app.services.opensearch_service import get_opensearch_client

    opensearch_client = get_opensearch_client()
    assert opensearch_client is not None

    if not opensearch_client.indices.exists(index=settings.OPENSEARCH_CHUNKS_INDEX):
        opensearch_client.indices.create(
            index=settings.OPENSEARCH_CHUNKS_INDEX,
            body={"mappings": {"properties": {"file_uuid": {"type": "keyword"}}}},
            request_timeout=TEST_INDEX_REQUEST_TIMEOUT_S,
        )


def build_world(
    label: str = "user",
    *,
    org_id: int | None = None,
    files: int = 2,
    voiceprints: tuple[str, list[list[float]]] | None = None,
) -> World:
    """A user with ``files`` indexed recordings, a speaker per file, a profile with an avatar,
    a comment on ANOTHER user's file, a chat conversation, and a lockout record.

    Each speaker's document goes to :data:`SPEAKER_INDEX` with no vector, which is all an
    erasure needs to find. ``voiceprints`` is ``(index, [vector per file])`` for a caller whose
    code under test READS the voiceprint (a profile recompute): the documents go to that index
    with those vectors instead.
    """
    from app.core.config import settings
    from app.core.security import get_password_hash
    from app.models.chat import ChatConversation
    from app.models.comment import Comment
    from app.models.media import MediaFile
    from app.models.speaker import Speaker
    from app.models.speaker import SpeakerProfile
    from app.models.user import User
    from app.services.opensearch_service import get_opensearch_client
    from app.utils.filename import get_safe_storage_filename

    opensearch_client = get_opensearch_client()
    assert opensearch_client is not None

    db = _db()
    try:
        tag = uuid_pkg.uuid4().hex[:10]
        users = []
        for who in ("subject", "other"):
            u = User(
                email=f"delres-e2e-erw{label}{who}-{tag}@example.com",
                full_name=f"erw {who}",
                hashed_password=get_password_hash("password123"),
                is_active=True,
                is_superuser=False,
                role="user",
            )
            db.add(u)
            users.append(u)
        db.commit()
        subject, other = users
        world = World(
            user_id=int(subject.id),
            email=str(subject.email),
            org_id=org_id,
            other_user_id=int(other.id),
        )

        def media(owner: User, org: int | None = None) -> MediaFile:
            fid = uuid_pkg.uuid4()
            row = MediaFile(
                uuid=fid,
                filename=f"e2e-delres-{fid.hex[:8]}.wav",
                storage_path=f"media/e2e-delres-{fid.hex}.wav",
                content_type="video/mp4",
                file_size=3,
                user_id=owner.id,
                organization_id=org,
                status="completed",
            )
            db.add(row)
            db.commit()
            # The key layout the upload pipeline writes (utils/filename.py): it needs the id.
            row.storage_path = get_safe_storage_filename("original.mp4", owner.id, row.id)
            row.thumbnail_path = get_safe_storage_filename("thumbnail.jpg", owner.id, row.id)
            db.commit()
            db.refresh(row)
            return row

        other_file = media(other, org_id)
        world.other_file_id = int(other_file.id)
        db.add(Comment(media_file_id=other_file.id, user_id=subject.id, text="erw comment"))
        db.add(ChatConversation(user_id=subject.id, organization_id=org_id, title="erw chat"))
        profile = SpeakerProfile(user_id=subject.id, organization_id=org_id, name="erw profile")
        profile.avatar_path = f"avatars/{subject.id}/{uuid_pkg.uuid4()}.png"
        db.add(profile)
        db.commit()
        db.refresh(profile)
        world.profile_uuid, world.avatar_key = str(profile.uuid), str(profile.avatar_path)
        _put(settings.MEDIA_BUCKET_NAME, world.avatar_key, world)

        _ensure_chunks_index()
        for _ in range(files):
            row = media(subject, org_id)
            fid, fuuid = int(row.id), str(row.uuid)
            world.file_ids.append(fid)
            world.file_uuids.append(fuuid)
            prefix = f"user_{subject.id}/file_{fid}"
            _put(settings.MEDIA_BUCKET_NAME, str(row.storage_path), world)
            _put(settings.MEDIA_BUCKET_NAME, str(row.thumbnail_path), world)
            # Not named by any file column: only a prefix sweep reaches it.
            _put(settings.MEDIA_BUCKET_NAME, f"{prefix}/stray.bin", world)
            _put(settings.MEDIA_BUCKET_NAME, f"temp/preprocess/{fuuid}/audio.wav", world)
            _put(settings.CACHE_BUCKET_NAME, f"derived/{fid}_erw", world)
            spk = Speaker(user_id=subject.id, media_file_id=row.id, name="SPEAKER_00")
            db.add(spk)
            db.commit()
            db.refresh(spk)
            world.speaker_uuids.append(str(spk.uuid))
            opensearch_client.index(
                index=settings.OPENSEARCH_TRANSCRIPT_INDEX,
                id=fuuid,
                body={"file_id": fid, "user_id": int(subject.id)},
            )
            opensearch_client.index(
                index=settings.OPENSEARCH_CHUNKS_INDEX,
                body={"file_uuid": fuuid, "doc_type": "chunk"},
            )
            speaker_doc: dict[str, object] = {"user_id": int(subject.id)}
            speaker_index = SPEAKER_INDEX
            if voiceprints is not None:
                speaker_index = voiceprints[0]
                speaker_doc["embedding"] = voiceprints[1][len(world.speaker_uuids) - 1]
            opensearch_client.index(index=speaker_index, id=str(spk.uuid), body=speaker_doc)
        opensearch_client.indices.refresh(index="_all")

        from app.auth import lockout

        # A well-formed record through the app's own writer (with its TTL): a bare "{}" with no
        # expiry outlived any run whose erasure did not reach this stage, and one such value
        # 500'd GET /admin/locked-accounts for the whole stack (wave Dec-13).
        lockout._save_record(
            lockout.LockoutRecord(identifier=world.email.lower(), failed_attempts=1)
        )
        return world
    finally:
        db.close()


def cleanup(world: World) -> None:
    """Remove whatever the erasure left, in every store.

    The stores are best effort (a store that is down has nothing of ours to find). The database
    is not: a step that fails is logged and the rest still run, and every failure is raised
    together at the end, so a stale account never survives unseen (D-032: one refused statement
    used to roll the whole cleanup back and say nothing).
    """
    from app.core.config import settings
    from app.services.opensearch_service import get_opensearch_client
    from app.services.storage.client import minio_client

    opensearch_client = get_opensearch_client()
    with contextlib.suppress(Exception):
        from app.auth import lockout_admin

        lockout_admin.erase_identifier(world.email)
    for bucket, key in world.objects:
        with contextlib.suppress(Exception):
            minio_client.remove_object(bucket, key)
    # No client, no OpenSearch residue to remove; the database cleanup below still runs.
    if opensearch_client is not None:
        for name in world.stray_indices:
            with contextlib.suppress(Exception):
                opensearch_client.indices.delete(index=name, ignore_unavailable=True)
        with contextlib.suppress(Exception):
            for index in (settings.OPENSEARCH_TRANSCRIPT_INDEX, settings.OPENSEARCH_CHUNKS_INDEX):
                opensearch_client.delete_by_query(
                    index=index,
                    body={
                        "query": {
                            "bool": {
                                "should": [
                                    {"ids": {"values": world.file_uuids}},
                                    {"terms": {"file_uuid": world.file_uuids}},
                                ]
                            }
                        }
                    },
                    conflicts="proceed",
                )
    _cleanup_database(world)


def _cleanup_database(world: World) -> None:
    """Delete the audit rows an erasure wrote, then each account with everything it owns."""
    ids = [world.user_id, world.other_user_id]
    failures: list[str] = []
    db = _db()
    try:
        # The audit tables refuse DELETE; this cleanup owns the rows it made (owner-only switch).
        db.execute(text("SELECT set_config('opentranscribe.audit_maintenance', 'on', true)"))
        for stmt in (
            "DELETE FROM erasure_receipt WHERE ledger_entry_id IN "
            "(SELECT id FROM erasure_ledger WHERE subject_user_id = ANY(:ids))",
            "DELETE FROM erasure_ledger WHERE subject_user_id = ANY(:ids)",
        ):
            db.execute(text(stmt), {"ids": ids})
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception("erasure world cleanup: audit rows")
        failures.append(f"audit rows: {type(exc).__name__}: {exc}")
    finally:
        db.close()
    # Both accounts' holds first: a comment on the other account's held file refuses this
    # account's deletion, so the order of the two deletes must not matter.
    db = _db()
    try:
        release_holds_of(db, ids)
    except Exception as exc:
        db.rollback()
        logger.exception("erasure world cleanup: releasing holds")
        failures.append(f"holds: {type(exc).__name__}: {exc}")
    finally:
        db.close()
    for user_id in ids:
        db = _db()
        try:
            delete_user_rows(db, user_id)
        except Exception as exc:
            logger.exception("erasure world cleanup: user %s", user_id)
            failures.append(f"user {user_id}: {type(exc).__name__}: {exc}")
        finally:
            db.close()
    if failures:
        raise TeardownIncompleteError(
            "erasure world cleanup left rows behind:\n  " + "\n  ".join(failures)
        )
