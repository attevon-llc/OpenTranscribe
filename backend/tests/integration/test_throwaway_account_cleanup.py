"""A throwaway account and its rows are gone after the world that made them is cleaned up (D-032).

The erasure receipt world (``erasure_receipt_world``) creates two ``delres-e2e-`` accounts and
three ``e2e-delres-`` files per call, and the lifecycle suites build on it. Its cleanup ran every
delete in ONE transaction inside a bare ``except Exception: rollback``: one refused statement
(a ``task`` row a profile withdrawal left, FK ``task.user_id``) rolled the whole thing back and
said nothing, so both accounts and their files stayed on the stack. The later e2e phase then
saw those files in the gallery with a thumbnail path and no object behind it (six 404s in the
console, run 4 shard s2). The litemode fixture had the same shape: the app auto-creates a
collection for the account, and a plain ORM delete of the user is refused by
``collection.user_id``.

Postgres only: nothing here needs MinIO or OpenSearch, so it runs against ``--throwaway-db``.
Select it with ``-m integration`` (the fast suite excludes the marker).
"""

from __future__ import annotations

import uuid as uuid_pkg

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.security import get_password_hash
from app.db.base import SessionLocal
from app.models.chat import ChatConversation
from app.models.collection import Collection
from app.models.comment import Comment
from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile
from app.models.user import User
from app.services.privacy import profile_lifecycle
from tests.fixtures.privacy_purge import capture_purges
from tests.integration import erasure_receipt_world as erw
from tests.integration.deletion_residue import TeardownIncompleteError

pytestmark = pytest.mark.integration


def _user(db, email: str) -> User:
    user = User(
        email=email,
        full_name="throwaway",
        hashed_password=get_password_hash("password123"),
        is_active=True,
        is_superuser=False,
        role="user",
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _file(db, owner: User) -> MediaFile:
    fid = uuid_pkg.uuid4()
    row = MediaFile(
        uuid=fid,
        filename=f"e2e-delres-{fid.hex[:8]}.wav",
        storage_path=f"media/e2e-delres-{fid.hex}.wav",
        content_type="video/mp4",
        file_size=3,
        user_id=owner.id,
        status="completed",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _database_world(monkeypatch) -> erw.World:
    """The erasure world's Postgres rows, plus a consent withdrawal (which leaves a task row)."""
    queued = capture_purges(monkeypatch)
    db = SessionLocal()
    try:
        tag = uuid_pkg.uuid4().hex[:10]
        subject = _user(db, f"delres-e2e-erwpwdsubject-{tag}@example.com")
        other = _user(db, f"delres-e2e-erwpwdother-{tag}@example.com")
        other_file = _file(db, other)
        own_files = [_file(db, subject), _file(db, subject)]
        db.add(Comment(media_file_id=other_file.id, user_id=subject.id, text="erw comment"))
        db.add(ChatConversation(user_id=subject.id, title="erw chat"))
        profile = SpeakerProfile(user_id=subject.id, name="erw profile")
        db.add(profile)
        db.commit()
        db.refresh(profile)
        for row in own_files:
            db.add(
                Speaker(
                    user_id=subject.id,
                    media_file_id=row.id,
                    name="SPEAKER_00",
                    profile_id=profile.id,
                )
            )
        db.commit()
        profile_lifecycle.withdraw(db, profile, actor=subject)
        assert queued, "the withdrawal must have queued its purge"
        return erw.World(
            user_id=int(subject.id),
            email=str(subject.email),
            org_id=None,
            file_ids=[int(r.id) for r in own_files],
            file_uuids=[str(r.uuid) for r in own_files],
            profile_uuid=str(profile.uuid),
            other_user_id=int(other.id),
            other_file_id=int(other_file.id),
        )
    finally:
        db.close()


def _survivors(world: erw.World) -> tuple[int, int, int]:
    """``(users, files, tasks)`` still in Postgres for the world's two accounts."""
    ids = [world.user_id, world.other_user_id]
    db = SessionLocal()
    try:

        def count(sql: str) -> int:
            return int(db.execute(text(sql), {"ids": ids}).scalar_one())

        return (
            count('SELECT count(*) FROM "user" WHERE id = ANY(:ids)'),
            count("SELECT count(*) FROM media_file WHERE user_id = ANY(:ids)"),
            count("SELECT count(*) FROM task WHERE user_id = ANY(:ids)"),
        )
    finally:
        db.close()


def test_cleanup_removes_the_accounts_files_and_tasks_a_withdrawal_left(monkeypatch):
    world = _database_world(monkeypatch)
    users, files, tasks = _survivors(world)
    assert (users, files) == (2, 3), "the seed itself is wrong"
    assert tasks >= 1, "the withdrawal must leave the task row that used to block the delete"

    erw.cleanup(world)

    assert _survivors(world) == (0, 0, 0)


def _hold_the_world(world: erw.World) -> list[int]:
    """Put the three holds a test can leave behind, and return the held file ids.

    The takedown flag on one of the subject's files (what the retention sweep test sets), a
    platform hold row on another, and a platform hold row on the OTHER account's file, on which
    the subject has a comment: that comment refuses the subject's deletion too.
    """
    from app.models.content_hold import AUTHORITY_PLATFORM
    from app.services.holds import content_hold_service as holds

    db = SessionLocal()
    try:
        subject = db.get(User, world.user_id)
        assert subject is not None
        flagged, hold_row_file = world.file_ids
        db.execute(text("UPDATE media_file SET legal_hold = true WHERE id = :i"), {"i": flagged})
        for owner_file_ids in ([hold_row_file], [world.other_file_id]):
            files = db.query(MediaFile).filter(MediaFile.id.in_(owner_file_ids)).all()
            holds.place_file_hold(
                db,
                org_id=None,
                actor=subject,
                files=files,
                reason="Seeded by the cleanup test",
                authority=AUTHORITY_PLATFORM,
            )
        db.commit()
        return [flagged, hold_row_file, world.other_file_id]
    finally:
        db.close()


def _held_count(world: erw.World) -> int:
    from app.services.accounts import user_deletion_queries as queries

    db = SessionLocal()
    try:
        return len(queries.held_file_ids(db, world.user_id)) + len(
            queries.held_file_ids(db, world.other_user_id)
        )
    finally:
        db.close()


def test_cleanup_releases_the_holds_a_test_left_and_removes_the_accounts(monkeypatch):
    world = _database_world(monkeypatch)
    held = _hold_the_world(world)
    assert _held_count(world) == len(held), "the seed itself is wrong: every file must be held"

    erw.cleanup(world)

    assert _survivors(world) == (0, 0, 0)


def test_cleanup_that_cannot_delete_an_account_fails_loudly(monkeypatch):
    world = _database_world(monkeypatch)

    def refuse(*_args, **_kwargs):
        raise RuntimeError("planted: the delete is refused")

    monkeypatch.setattr(erw, "delete_user_rows", refuse)
    try:
        with pytest.raises(TeardownIncompleteError, match="planted"):
            erw.cleanup(world)
        assert _survivors(world)[0] == 2, "control: the planted failure really left the accounts"
    finally:
        monkeypatch.undo()
        erw.cleanup(world)
    assert _survivors(world) == (0, 0, 0)


def test_a_throwaway_account_holding_an_auto_made_collection_is_deleted():
    from tests.integration.throwaway_accounts import delete_user_rows

    db = SessionLocal()
    try:
        user = _user(db, f"litemode-{uuid_pkg.uuid4().hex[:8]}@example.invalid")
        user_id = int(user.id)
        # What auto-labelling creates for any account that uploads: a collection no test names.
        db.add(Collection(name="Auto-labelled topics", user_id=user_id))
        db.commit()

        db.delete(db.get(User, user_id))
        with pytest.raises(IntegrityError, match="collection"):
            db.commit()  # control: the plain delete the litemode fixture used is refused
        db.rollback()

        delete_user_rows(db, user_id)

        assert db.get(User, user_id) is None
        assert (
            db.execute(
                text("SELECT count(*) FROM collection WHERE user_id = :u"), {"u": user_id}
            ).scalar_one()
            == 0
        )
    finally:
        db.close()
