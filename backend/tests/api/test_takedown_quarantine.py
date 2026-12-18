"""Abuse / DMCA / safe-harbor takedown (quarantine) regression tests — 6.4.

Covers the takedown invariants on the real DB via the savepoint ``db_session``
fixture (no MinIO/OpenSearch needed — the storage legal-hold is best-effort and
patched/ignored here, and the search exclusion is asserted at the predicate
level):

  * A quarantined file 404s for its OWNER on the per-resource access gate
    (``get_file_by_uuid_with_permission``) — and on every surface that goes
    through it (detail/stream/download).

    ⚠️ ``GET /files/{uuid}/thumbnail`` does **not** go through that helper (it
    resolves with plain ``get_file_by_uuid`` because it must also serve
    anonymous callers on public files), so this module's gate tests say nothing
    about it. That was a false coverage claim here for as long as issue #817 was
    open, during which a taken-down public file streamed its thumbnail to
    unauthenticated callers. It now calls ``is_unavailable`` directly, and the
    route-level regression tests for it live beside the other thumbnail tests in
    ``tests/api/test_files_streaming.py`` — not here.
  * An ADMIN still resolves the quarantined file (for review).
  * Releasing restores access for the owner and clears the legal-hold.
  * ``exclude_unavailable`` drops the file from a list/gallery query for normal
    users but leaves it for the admin "see all" branch.
  * Community invariance: a never-quarantined file is unaffected.
  * DMCA §512(g) owner notices (issue #262 item f): the OWNER is notified on
    quarantine (reason + counter-notice contact, no admin identity) and on
    release, and a notification failure never breaks either action.
"""

import json
import uuid as uuid_pkg

import pytest
from fixtures.cursor_pages import api_rows
from redis.exceptions import RedisError

from app.core.enums import FileStatus
from app.core.exceptions import ResourceNotFoundError
from app.models.media import MediaFile
from app.models.user import User
from app.services.access.uuid_helpers import get_file_by_uuid_with_permission
from app.services.files.file_availability import exclude_unavailable
from app.services.files.file_availability import is_unavailable
from app.services.takedown.takedown_service import TakedownActor
from app.services.takedown.takedown_service import quarantine_file
from app.services.takedown.takedown_service import release_file


def _mk_user(db, *, admin: bool = False) -> User:
    from app.core.security import get_password_hash

    uid = str(uuid_pkg.uuid4())[:8]
    user = User(
        email=f"{'admin' if admin else 'user'}_{uid}@example.com",
        full_name="Takedown test user",
        hashed_password=get_password_hash("password123"),
        is_active=True,
        is_superuser=admin,
        role="super_admin" if admin else "user",
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _mk_file(db, *, owner: User) -> MediaFile:
    fuuid = uuid_pkg.uuid4()
    f = MediaFile(
        uuid=fuuid,
        filename=f"f_{str(fuuid)[:8]}.mp4",
        # No real object — keeps the best-effort S3 legal-hold a harmless no-op.
        storage_path="",
        content_type="video/mp4",
        file_size=1000,
        user_id=owner.id,
        status=FileStatus.COMPLETED,
    )
    db.add(f)
    db.commit()
    db.refresh(f)
    return f


@pytest.fixture
def world(db_session):
    db = db_session
    owner = _mk_user(db, admin=False)
    admin = _mk_user(db, admin=True)
    file = _mk_file(db, owner=owner)
    return db, owner, admin, file


class TestQuarantineAccessGate:
    def test_owner_can_reach_file_before_takedown(self, world):
        db, owner, _admin, file = world
        got = get_file_by_uuid_with_permission(db, str(file.uuid), owner.id, allow_public=True)
        assert got.id == file.id

    def test_quarantine_hides_file_from_owner(self, world):
        """A taken-down file 404s for its owner (every read surface uses this)."""
        db, owner, admin, file = world
        quarantine_file(
            db,
            file,
            actor=TakedownActor.platform(admin),
            reason="DMCA-12345",
            legal_hold=True,
            operator_action_reason="operator action (test)",
        )

        with pytest.raises(ResourceNotFoundError) as exc:
            get_file_by_uuid_with_permission(db, str(file.uuid), owner.id, allow_public=True)
        assert exc.value.status_code == 404

    def test_quarantined_file_still_visible_to_admin(self, world):
        """Admins keep visibility (the platform bypass passes the gate) for review."""
        from app.services.access.platform_bypass import build_bypass

        db, owner, admin, file = world
        quarantine_file(
            db,
            file,
            actor=TakedownActor.platform(admin),
            reason="abuse report 7",
            legal_hold=True,
            operator_action_reason="operator action (test)",
        )

        got = get_file_by_uuid_with_permission(
            db, str(file.uuid), admin.id, bypass=build_bypass(db, admin, None), allow_public=True
        )
        assert got.id == file.id
        assert got.is_quarantined is True

    def test_release_restores_owner_access(self, world):
        """Releasing the file restores the owner's access and clears the hold."""
        db, owner, admin, file = world
        quarantine_file(
            db,
            file,
            actor=TakedownActor.platform(admin),
            reason="mistaken",
            legal_hold=True,
            operator_action_reason="operator action (test)",
        )
        assert file.legal_hold is True

        release_file(db, file, actor=TakedownActor.platform(admin))
        assert file.is_quarantined is False
        assert file.legal_hold is False
        assert file.quarantined_by is None
        assert file.status == FileStatus.COMPLETED

        got = get_file_by_uuid_with_permission(db, str(file.uuid), owner.id, allow_public=True)
        assert got.id == file.id


class TestQuarantineState:
    def test_quarantine_sets_metadata(self, world):
        db, _owner, admin, file = world
        quarantine_file(
            db,
            file,
            actor=TakedownActor.platform(admin),
            reason="copyright claim",
            legal_hold=True,
            operator_action_reason="operator action (test)",
        )
        assert file.is_quarantined is True
        assert file.quarantine_reason == "copyright claim"
        assert file.quarantined_at is not None
        assert file.quarantined_by == admin.id
        assert file.legal_hold is True
        assert file.status == FileStatus.QUARANTINED

    def test_quarantine_without_legal_hold(self, world):
        db, _owner, admin, file = world
        quarantine_file(
            db,
            file,
            actor=TakedownActor.platform(admin),
            reason="no hold",
            legal_hold=False,
            operator_action_reason="operator action (test)",
        )
        assert file.is_quarantined is True
        assert file.legal_hold is False

    def test_is_unavailable_helper(self, world):
        db, _owner, admin, file = world
        # Not quarantined: visible to everyone.
        assert is_unavailable(file) is False
        quarantine_file(
            db,
            file,
            actor=TakedownActor.platform(admin),
            reason="x",
            legal_hold=False,
            operator_action_reason="operator action (test)",
        )
        # Quarantined: hidden from non-admin, visible to admin.
        assert is_unavailable(file) is True
        assert is_unavailable(file, platform_reached=True) is False


class TestExcludeQuarantinedPredicate:
    def test_exclude_drops_quarantined_for_user(self, world):
        """The gallery/list predicate removes a taken-down file for normal users."""
        db, owner, admin, file = world
        quarantine_file(
            db,
            file,
            actor=TakedownActor.platform(admin),
            reason="hidden",
            legal_hold=False,
            operator_action_reason="operator action (test)",
        )

        base = db.query(MediaFile).filter(MediaFile.user_id == owner.id)
        visible = exclude_unavailable(base).all()
        ids = {f.id for f in visible}
        assert file.id not in ids

    def test_admin_branch_keeps_quarantined(self, world):
        """include_quarantined=True (admin 'see all') leaves the file in."""
        db, owner, admin, file = world
        quarantine_file(
            db,
            file,
            actor=TakedownActor.platform(admin),
            reason="hidden",
            legal_hold=False,
            operator_action_reason="operator action (test)",
        )

        base = db.query(MediaFile).filter(MediaFile.user_id == owner.id)
        visible = exclude_unavailable(base, include_quarantined=True).all()
        ids = {f.id for f in visible}
        assert file.id in ids

    def test_non_quarantined_file_unaffected(self, world):
        """Community invariance: a normal file passes the exclusion unchanged."""
        db, owner, _admin, file = world
        base = db.query(MediaFile).filter(MediaFile.user_id == owner.id)
        ids = {f.id for f in exclude_unavailable(base).all()}
        assert file.id in ids


class TestQuarantineAuditOrgStamp:
    """Issue #262a: takedown/release audit events carry the file's tenant."""

    def test_quarantine_audit_stamped_with_file_org(self, world):
        import uuid as _uuid
        from unittest.mock import patch

        from app.models.organization import Organization

        db, _owner, admin, file = world
        org = Organization(
            external_org_id=f"org_{_uuid.uuid4().hex[:8]}", name="Q Org", is_active=True
        )
        db.add(org)
        db.commit()
        db.refresh(org)
        file.organization_id = org.id
        db.commit()

        calls = []
        with patch("app.services.takedown.takedown_notices.audit_logger") as fake_audit:
            fake_audit.log.side_effect = lambda **kw: calls.append(kw)
            quarantine_file(
                db,
                file,
                actor=TakedownActor.platform(admin),
                reason="dmca",
                legal_hold=False,
                operator_action_reason="operator action (test)",
            )
            release_file(db, file, actor=TakedownActor.platform(admin), clear_legal_hold=False)

        assert len(calls) == 2
        assert all(c["organization_id"] == org.id for c in calls)

    def test_personal_file_audit_has_no_org(self, world):
        from unittest.mock import patch

        db, _owner, admin, file = world
        calls = []
        with patch("app.services.takedown.takedown_notices.audit_logger") as fake_audit:
            fake_audit.log.side_effect = lambda **kw: calls.append(kw)
            quarantine_file(
                db,
                file,
                actor=TakedownActor.platform(admin),
                reason="x",
                legal_hold=False,
                operator_action_reason="operator action (test)",
            )

        assert calls[0]["organization_id"] is None


class TestCollectionCountsExcludeQuarantined:
    """Issue #262g: collection member counts (and the paginated member list)
    must not include quarantined files for non-admins — a count/list mismatch
    would leak the takedown."""

    def _mk_collection_with_files(self, db, owner, *, quarantine_one: bool):
        from app.models.collection import Collection
        from app.models.collection import CollectionMember

        coll = Collection(
            uuid=uuid_pkg.uuid4(),
            name=f"coll_{uuid_pkg.uuid4().hex[:8]}",
            user_id=owner.id,
        )
        db.add(coll)
        db.commit()
        db.refresh(coll)

        visible = _mk_file(db, owner=owner)
        hidden = _mk_file(db, owner=owner)
        if quarantine_one:
            hidden.is_quarantined = True
            db.commit()
        db.add_all(
            [
                CollectionMember(collection_id=coll.id, media_file_id=visible.id),
                CollectionMember(collection_id=coll.id, media_file_id=hidden.id),
            ]
        )
        db.commit()
        return coll, visible, hidden

    def test_visible_media_counts_helper(self, world):
        from app.services.media_collections.collection_queries import visible_media_counts

        db, owner, _admin, _file = world
        coll, _visible, _hidden = self._mk_collection_with_files(db, owner, quarantine_one=True)

        user_counts = visible_media_counts(db, [coll.id], include_quarantined=False)
        admin_counts = visible_media_counts(db, [coll.id], include_quarantined=True)
        assert user_counts.get(coll.id, 0) == 1
        assert admin_counts.get(coll.id, 0) == 2

    def test_visible_media_counts_empty_collection(self, world):
        """A collection with zero members simply has no row (callers .get 0)."""
        from app.services.media_collections.collection_queries import visible_media_counts

        db = world[0]
        assert visible_media_counts(db, [], include_quarantined=False) == {}

    def test_list_collections_count_hides_quarantined(self, client, world):
        db, owner, _admin, _file = world
        coll, _visible, _hidden = self._mk_collection_with_files(db, owner, quarantine_one=True)

        resp = client.post(
            "/api/auth/token",
            data={"username": owner.email, "password": "password123"},
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        assert resp.status_code == 200
        headers = {"Authorization": f"Bearer {resp.json()['access_token']}"}

        listing = api_rows(
            client, "/api/collections", params={"ownership": "mine"}, headers=headers
        )
        counts = {c["name"]: c["media_count"] for c in listing}
        assert counts[coll.name] == 1  # quarantined member hidden from the count

    def test_collection_media_listing_hides_quarantined(self, client, world):
        db, owner, _admin, _file = world
        coll, visible, hidden = self._mk_collection_with_files(db, owner, quarantine_one=True)

        resp = client.post(
            "/api/auth/token",
            data={"username": owner.email, "password": "password123"},
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        assert resp.status_code == 200
        headers = {"Authorization": f"Bearer {resp.json()['access_token']}"}

        media = client.get(f"/api/collections/{coll.uuid}/media", headers=headers)
        assert media.status_code == 200
        body = media.json()
        uuids = {item["uuid"] for item in body["items"]}
        assert str(visible.uuid) in uuids
        assert str(hidden.uuid) not in uuids
        assert body["total"] == 1


class TestPriorStatusRestore:
    def test_release_restores_pre_quarantine_status(self, world):
        """A file quarantined while ERROR must release back to ERROR, not
        COMPLETED (v371 pre_quarantine_status)."""
        db, _owner, admin, file = world
        file.status = FileStatus.ERROR
        db.commit()

        quarantine_file(
            db,
            file,
            actor=TakedownActor.platform(admin),
            reason="test",
            operator_action_reason="operator action (test)",
        )
        assert file.status == FileStatus.QUARANTINED
        assert file.pre_quarantine_status == FileStatus.ERROR.value

        release_file(db, file, actor=TakedownActor.platform(admin))
        assert file.status == FileStatus.ERROR
        assert file.pre_quarantine_status is None

    def test_requarantine_keeps_original_prior_status(self, world):
        """Re-quarantining an already-quarantined file must not overwrite the
        recorded prior status with QUARANTINED."""
        db, _owner, admin, file = world
        file.status = FileStatus.COMPLETED
        db.commit()

        quarantine_file(
            db,
            file,
            actor=TakedownActor.platform(admin),
            reason="first",
            operator_action_reason="operator action (test)",
        )
        quarantine_file(
            db,
            file,
            actor=TakedownActor.platform(admin),
            reason="second (refresh)",
            operator_action_reason="operator action (test)",
        )
        assert file.pre_quarantine_status == FileStatus.COMPLETED.value

        release_file(db, file, actor=TakedownActor.platform(admin))
        assert file.status == FileStatus.COMPLETED

    def test_release_falls_back_to_completed_without_recorded_status(self, world):
        """Rows quarantined before v371 have no recorded prior status — release
        falls back to COMPLETED."""
        db, _owner, admin, file = world
        quarantine_file(
            db,
            file,
            actor=TakedownActor.platform(admin),
            reason="test",
            operator_action_reason="operator action (test)",
        )
        file.pre_quarantine_status = None
        db.commit()

        release_file(db, file, actor=TakedownActor.platform(admin))
        assert file.status == FileStatus.COMPLETED

    def test_a_file_quarantined_mid_transcription_survives_pipeline_completion_and_release(
        self, world
    ):
        """The actual issue #824 defect, reproduced end to end: quarantine a file
        while it is still PROCESSING, let the pipeline's own completion writer run
        (exactly as it would for real, unaware the file was just taken down), then
        release. Before the fix this left the file stuck at PROCESSING forever with
        completed_at still None: release_file only restores from
        pre_quarantine_status when status == QUARANTINED, and an unguarded second
        writer (file_status.update_media_file_status) had already overwritten that
        display status by the time the pipeline finished."""
        from app.tasks.transcription.storage import update_media_file_transcription_status

        db, _owner, admin, file = world
        file.status = FileStatus.PROCESSING
        db.commit()

        quarantine_file(
            db,
            file,
            actor=TakedownActor.platform(admin),
            reason="mid-transcription takedown",
            operator_action_reason="operator action (test)",
        )
        assert file.status == FileStatus.QUARANTINED
        assert file.pre_quarantine_status == FileStatus.PROCESSING.value

        # The pipeline finishes, unaware the file was just taken down.
        update_media_file_transcription_status(
            db, file.id, [{"start": 0.0, "end": 1.0, "text": "hello"}], language="en"
        )
        db.refresh(file)
        assert file.status == FileStatus.QUARANTINED, (
            "still display-quarantined while the hold is in effect"
        )
        assert file.pre_quarantine_status == FileStatus.COMPLETED.value
        assert file.completed_at is not None

        release_file(db, file, actor=TakedownActor.platform(admin))
        assert file.status == FileStatus.COMPLETED, (
            "must release to COMPLETED, not be stuck at PROCESSING -- the issue #824 defect"
        )
        assert file.completed_at is not None
        assert file.pre_quarantine_status is None


class TestCorpusVersionBump:
    """Issue #817 item 9: a takedown/release must bump the chat retrieval cache's
    corpus version, mirroring ``tests/integration/test_rename_propagation_chunks.py``'s
    ``test_propagation_bumps_the_chat_corpus_version``. Otherwise a cached chat
    retrieval or ``/search`` response can outlive the takedown for the rest of
    the cache TTL."""

    def test_quarantining_bumps_the_corpus_version(self, world, monkeypatch):
        from app.services.chat import retrieval_cache

        db, _owner, admin, file = world
        bumps: list[int] = []
        monkeypatch.setattr(retrieval_cache, "bump_corpus_version", lambda: bumps.append(1))

        quarantine_file(
            db,
            file,
            actor=TakedownActor.platform(admin),
            reason="DMCA-corpus",
            operator_action_reason="operator action (test)",
        )

        assert len(bumps) == 1

    def test_releasing_bumps_the_corpus_version_too(self, world, monkeypatch):
        from app.services.chat import retrieval_cache

        db, _owner, admin, file = world
        quarantine_file(
            db,
            file,
            actor=TakedownActor.platform(admin),
            reason="DMCA-corpus",
            operator_action_reason="operator action (test)",
        )

        bumps: list[int] = []
        monkeypatch.setattr(retrieval_cache, "bump_corpus_version", lambda: bumps.append(1))

        release_file(db, file, actor=TakedownActor.platform(admin))

        assert len(bumps) == 1


class TestOwnerNotification:
    """DMCA §512(g) owner notices — the quarantined file 404s for its owner,
    so the persistent notification is the owner's only takedown/counter-notice
    surface (issue #262 item f)."""

    @pytest.fixture
    def sent(self, monkeypatch):
        """Capture ``send_task_notification`` calls (patched at its home module,
        which the service imports lazily at call time)."""
        calls: list[dict] = []

        def fake_send(user_id, event_type, **kwargs):
            calls.append({"user_id": user_id, "event_type": event_type, **kwargs})
            return True

        monkeypatch.setattr(
            "app.services.notifications.notification_service.send_task_notification", fake_send
        )
        return calls

    def test_owner_notified_on_quarantine(self, world, sent, monkeypatch):
        """Quarantine sends the OWNER one `file_takedown` notice carrying the
        file name, the reason, and the abuse-contact address — and nothing
        identifying the acting admin."""
        from app.core.config import settings

        db, owner, admin, file = world
        monkeypatch.setattr(settings, "ABUSE_CONTACT_EMAIL", "abuse@deploy.example")

        quarantine_file(
            db,
            file,
            actor=TakedownActor.platform(admin),
            reason="DMCA notice #777",
            operator_action_reason="operator action (test)",
        )

        assert len(sent) == 1
        note = sent[0]
        assert note["user_id"] == owner.id
        assert note["event_type"] == "file_takedown"
        assert note["status"] == "warning"
        extra = note["extra"]
        assert extra["file_uuid"] == str(file.uuid)
        assert extra["filename"] == file.filename
        assert extra["reason"] == "DMCA notice #777"
        assert extra["abuse_contact_email"] == "abuse@deploy.example"
        # No dead link: the file 404s for the owner, so no `file_id` (the panel
        # only renders a file link when `file_id` is present).
        assert "file_id" not in extra
        # No leakage of the acting admin's identity anywhere in the payload.
        blob = json.dumps(note, default=str)
        assert admin.email not in blob
        assert "quarantined_by" not in blob
        # The message itself carries the counter-notice contact + file UUID.
        assert "abuse@deploy.example" in note["message"]
        assert str(file.uuid) in note["message"]

    def test_takedown_notice_without_abuse_contact(self, world, sent, monkeypatch):
        """With ABUSE_CONTACT_EMAIL unset the notice still goes out, directing
        the owner to the service operator."""
        from app.core.config import settings

        db, owner, admin, file = world
        monkeypatch.setattr(settings, "ABUSE_CONTACT_EMAIL", "")

        quarantine_file(
            db,
            file,
            actor=TakedownActor.platform(admin),
            reason="AUP violation",
            operator_action_reason="operator action (test)",
        )

        assert len(sent) == 1
        assert sent[0]["extra"]["abuse_contact_email"] == ""
        assert "service operator" in sent[0]["message"]

    def test_owner_notified_on_release(self, world, sent):
        """Release sends the OWNER a `file_takedown_released` notice with a
        working file link (access is restored, so `file_id` is included)."""
        db, owner, admin, file = world
        quarantine_file(
            db,
            file,
            actor=TakedownActor.platform(admin),
            reason="disputed",
            operator_action_reason="operator action (test)",
        )
        release_file(db, file, actor=TakedownActor.platform(admin))

        assert len(sent) == 2
        note = sent[1]
        assert note["user_id"] == owner.id
        assert note["event_type"] == "file_takedown_released"
        assert note["status"] == "completed"
        assert note["extra"]["file_id"] == str(file.uuid)
        assert note["extra"]["filename"] == file.filename
        blob = json.dumps(note, default=str)
        assert admin.email not in blob

    def test_notice_prefers_title_over_filename(self, world, sent):
        """The human-facing name is the media title when one was extracted."""
        db, _owner, admin, file = world
        file.title = "Quarterly All-Hands"
        db.commit()

        quarantine_file(
            db,
            file,
            actor=TakedownActor.platform(admin),
            reason="report 9",
            operator_action_reason="operator action (test)",
        )
        assert sent[0]["extra"]["filename"] == "Quarterly All-Hands"

    def test_notification_failure_never_breaks_takedown(self, world, monkeypatch):
        """Failure containment: a raising notifier must not break the takedown
        or the release — the DB action and audit still complete."""

        def boom(*_args, **_kwargs):
            raise RedisError("redis down")

        monkeypatch.setattr(
            "app.services.notifications.notification_service.send_task_notification", boom
        )
        db, owner, admin, file = world

        quarantine_file(
            db,
            file,
            actor=TakedownActor.platform(admin),
            reason="DMCA-1",
            legal_hold=True,
            operator_action_reason="operator action (test)",
        )
        assert file.is_quarantined is True
        assert file.legal_hold is True

        release_file(db, file, actor=TakedownActor.platform(admin))
        assert file.is_quarantined is False
