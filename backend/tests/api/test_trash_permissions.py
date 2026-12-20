"""Who may trash, restore, list and delete forever (issue #1101, plan section 3.6).

| Action | Personal scope | Organization scope | Platform role |
|---|---|---|---|
| Trash, restore | owner | owner, or ``org:admin`` of the file's org | write reach |
| List | own | own; ``org:admin`` the whole org trash | ``sees_all_in_scope`` |
| Delete forever, empty | owner | ``org:admin`` only | none under a grant |

Sharing reaches nothing in the trash: an editor share can neither trash (issue #1103) nor see,
restore or purge a trashed file. In multi-tenant mode a platform admin reaches a tenant's
trash only through a support grant; only a WRITE grant restores, and no grant deletes forever.
"""

from __future__ import annotations

import uuid

import pytest
from fixtures.api_actor import ApiActor
from fixtures.media_rows import add_collection_share
from fixtures.media_rows import add_media_file
from fixtures.media_rows import add_organization

from app.models.audit_outbox import AuditOutbox
from app.models.media import MediaFile
from app.services.trash import trash_service

TRASH = "/api/files/trash"


@pytest.fixture(autouse=True)
def _no_external_destroy(monkeypatch):
    monkeypatch.setattr(
        "app.services.files.file_cleanup_service.delete_file_storage_artifacts",
        lambda *_a, **_k: True,
    )
    monkeypatch.setattr(
        "app.services.files.file_cleanup_service._cleanup_opensearch_for_file", lambda *_a: []
    )


def _file(db, owner, organization_id=None) -> MediaFile:
    row: MediaFile = add_media_file(
        db, owner.id, prefix="trash_perm", organization_id=organization_id
    )
    return row


def _trashed(db, owner, organization_id=None) -> MediaFile:
    media_file = _file(db, owner, organization_id)
    trash_service.trash_files(db, [media_file], actor=owner, request=None, bypass=None)
    return media_file


def _share(owner_actor, media_file, grantee_actor) -> None:
    add_collection_share(
        owner_actor.db, owner_actor.user, media_file, grantee_actor.user, permission="editor"
    )


def _listed(actor) -> set[str]:
    response = actor.get(TRASH)
    assert response.status_code == 200, response.text
    return {item["uuid"] for item in response.json()["items"]}


def _is_trashed(db, media_file) -> bool:
    db.expire_all()
    row = db.get(MediaFile, media_file.id)
    return row is not None and row.deleted_at is not None


def _restore_and_purge(actor, media_file) -> tuple[int, int]:
    restore = actor.post(f"/api/files/{media_file.uuid}/restore")
    purge = actor.delete(f"/api/files/{media_file.uuid}/purge")
    return restore.status_code, purge.status_code


def _bulk(actor, action: str, *uuids):
    return actor.post(
        "/api/files/management/bulk-action",
        json={"action": action, "file_uuids": [str(u) for u in uuids]},
    )


# --------------------------------------------------------------------------- personal scope


def test_personal_owner_may_do_everything(as_owner):
    media_file = _file(as_owner.db, as_owner.user)
    path = f"/api/files/{media_file.uuid}"

    assert as_owner.delete(path).status_code == 204
    assert str(media_file.uuid) in _listed(as_owner)
    assert as_owner.post(f"{path}/restore").status_code == 200
    as_owner.delete(path)
    assert as_owner.delete(f"{path}/purge").status_code == 202


def test_an_editor_share_reaches_nothing_in_the_trash(as_owner, as_guest):
    live = _file(as_owner.db, as_owner.user)
    _share(as_owner, live, as_guest)
    trashed = _trashed(as_owner.db, as_owner.user)
    _share(as_owner, trashed, as_guest)

    assert as_guest.delete(f"/api/files/{live.uuid}").status_code == 403
    assert str(trashed.uuid) not in _listed(as_guest)
    assert _restore_and_purge(as_guest, trashed) == (404, 404)
    assert _is_trashed(as_owner.db, trashed)


def test_a_stranger_cannot_purge_a_live_file_by_guessing(as_owner, as_guest):
    """A live file the caller may not delete answers 404, not FILE_NOT_IN_TRASH."""
    media_file = _file(as_owner.db, as_owner.user)

    response = as_guest.delete(f"/api/files/{media_file.uuid}/purge")

    assert response.status_code == 404


# --------------------------------------------------------------------------- organization scope


def test_an_org_member_trashes_and_restores_their_own_file_but_cannot_purge_it(
    as_owner, org_context
):
    org = add_organization(as_owner.db, "trash-perm")
    media_file = _file(as_owner.db, as_owner.user, org.id)
    org_context(org_id=org.id, org_role="org:member", only_for=as_owner.user.id)
    path = f"/api/files/{media_file.uuid}"

    assert as_owner.delete(path).status_code == 204
    assert str(media_file.uuid) in _listed(as_owner)
    assert as_owner.delete(f"{path}/purge").status_code == 403
    assert as_owner.post("/api/files/trash/empty").status_code == 403
    assert _is_trashed(as_owner.db, media_file), "a member's empty-trash purged org content"
    row = next(i for i in as_owner.get(TRASH).json()["items"] if i["uuid"] == str(media_file.uuid))
    assert (row["can_restore"], row["can_purge"]) == (True, False)
    assert as_owner.post(f"{path}/restore").status_code == 200


def test_an_org_member_does_not_see_another_members_trash(as_owner, as_guest, org_context):
    org = add_organization(as_owner.db, "trash-perm")
    media_file = _trashed(as_owner.db, as_owner.user, org.id)
    org_context(org_id=org.id, org_role="org:member", only_for=as_guest.user.id)

    assert str(media_file.uuid) not in _listed(as_guest)
    assert as_guest.post(f"/api/files/{media_file.uuid}/restore").status_code == 404


def test_an_org_admin_manages_the_whole_org_trash(as_owner, as_guest, org_context):
    org = add_organization(as_owner.db, "trash-perm")
    to_restore = _file(as_owner.db, as_owner.user, org.id)
    to_purge = _trashed(as_owner.db, as_owner.user, org.id)
    to_empty = _trashed(as_owner.db, as_owner.user, org.id)
    org_context(org_id=org.id, org_role="org:admin", only_for=as_guest.user.id)

    assert as_guest.delete(f"/api/files/{to_restore.uuid}").status_code == 204
    assert {str(to_restore.uuid), str(to_purge.uuid), str(to_empty.uuid)} <= _listed(as_guest)
    assert as_guest.post(f"/api/files/{to_restore.uuid}/restore").status_code == 200
    assert as_guest.delete(f"/api/files/{to_purge.uuid}/purge").status_code == 202
    empty = as_guest.post("/api/files/trash/empty")
    # to_purge is already due but not yet destroyed (no worker here), so it is queued again.
    assert (empty.status_code, empty.json()) == (202, {"queued": 2})


def test_an_org_admin_of_another_org_reaches_nothing(as_owner, as_guest, org_context):
    org = add_organization(as_owner.db, "trash-perm")
    elsewhere = add_organization(as_owner.db, "trash-perm")
    live = _file(as_owner.db, as_owner.user, org.id)
    trashed = _trashed(as_owner.db, as_owner.user, org.id)
    org_context(org_id=elsewhere.id, org_role="org:admin", only_for=as_guest.user.id)

    assert as_guest.delete(f"/api/files/{live.uuid}").status_code == 403
    assert str(trashed.uuid) not in _listed(as_guest)
    assert _restore_and_purge(as_guest, trashed) == (404, 404)


def test_an_org_admin_cannot_reach_a_members_personal_trash(as_owner, as_guest, org_context):
    org = add_organization(as_owner.db, "trash-perm")
    personal = _trashed(as_owner.db, as_owner.user, None)
    org_context(org_id=org.id, org_role="org:admin", only_for=as_guest.user.id)

    assert as_guest.post(f"/api/files/{personal.uuid}/restore").status_code == 404


def test_the_bulk_trash_verbs_report_per_file(as_owner, org_context):
    org = add_organization(as_owner.db, "trash-perm")
    own_personal = _trashed(as_owner.db, as_owner.user, None)
    own_org = _trashed(as_owner.db, as_owner.user, org.id)

    personal = _bulk(as_owner, "purge", own_personal.uuid)
    assert [r["success"] for r in personal.json()] == [True]

    org_context(org_id=org.id, org_role="org:member", only_for=as_owner.user.id)
    mixed = _bulk(as_owner, "purge", own_org.uuid, uuid.uuid4())
    assert mixed.status_code == 200
    assert [(r["success"], r["error"]) for r in mixed.json()] == [
        (False, "FORBIDDEN"),
        (False, "NOT_FOUND"),
    ]
    restore = _bulk(as_owner, "restore", own_org.uuid)
    assert [r["success"] for r in restore.json()] == [True]


# --------------------------------------------------------------------------- platform roles


def test_a_single_tenant_platform_admin_reaches_every_trash(
    as_owner, client, admin_token_headers, db_session
):
    admin = ApiActor(client, None, admin_token_headers, db_session)
    trashed = _trashed(db_session, as_owner.user)

    assert str(trashed.uuid) in _listed(admin)
    assert admin.post(f"/api/files/{trashed.uuid}/restore").status_code == 200
    admin.delete(f"/api/files/{trashed.uuid}")
    assert admin.delete(f"/api/files/{trashed.uuid}/purge").status_code == 202


def test_a_multi_tenant_admin_without_a_grant_reaches_no_tenant_trash(support_world):
    w = support_world
    trash_service.trash_files(w.db, [w.file], actor=w.owner, request=None, bypass=None)

    assert str(w.file.uuid) not in _listed(ApiActor(w.client, None, w.admin_headers, w.db))
    restore = w.client.post(f"/api/files/{w.file.uuid}/restore", headers=w.admin_headers)
    purge = w.client.delete(f"/api/files/{w.file.uuid}/purge", headers=w.admin_headers)
    assert (restore.status_code, purge.status_code) == (404, 404)
    assert _is_trashed(w.db, w.file)


def test_a_read_grant_lists_the_tenant_trash_but_cannot_restore_or_purge(support_world):
    w = support_world
    trash_service.trash_files(w.db, [w.file], actor=w.owner, request=None, bypass=None)
    headers = w.with_grant(w.active_grant(level="read"))

    assert str(w.file.uuid) in _listed(ApiActor(w.client, None, headers, w.db))
    restore = w.client.post(f"/api/files/{w.file.uuid}/restore", headers=headers)
    purge = w.client.delete(f"/api/files/{w.file.uuid}/purge", headers=headers)
    assert (restore.status_code, purge.status_code) == (403, 403)
    assert _is_trashed(w.db, w.file)


def test_a_write_grant_restores_inside_its_tenant_only(support_world):
    w = support_world
    for f in (w.file, w.other_org_file):
        trash_service.trash_files(w.db, [f], actor=w.owner, request=None, bypass=None)
    headers = w.with_grant(w.active_grant(level="write"))

    listed = _listed(ApiActor(w.client, None, headers, w.db))
    assert str(w.file.uuid) in listed
    assert str(w.other_org_file.uuid) not in listed
    other = w.client.post(f"/api/files/{w.other_org_file.uuid}/restore", headers=headers)
    assert other.status_code == 404
    restore = w.client.post(f"/api/files/{w.file.uuid}/restore", headers=headers)
    assert restore.status_code == 200, restore.text


def _trash_state(db, media_file) -> tuple[bool, object]:
    """Whether the row exists and trashed, and the purge time marking it would have moved."""
    db.expire_all()
    row = db.get(MediaFile, media_file.id)
    return (row is not None and row.deleted_at is not None, row.purge_after if row else None)


def _outbox_count(db) -> int:
    return int(db.query(AuditOutbox).count())


def test_a_write_grant_cannot_delete_forever(support_world):
    """Owner ruling 2026-12-20 (D-009): a grant never destroys tenant data, trash included."""
    w = support_world
    trash_service.trash_files(w.db, [w.file], actor=w.owner, request=None, bypass=None)
    before, outbox = _trash_state(w.db, w.file), _outbox_count(w.db)
    headers = w.with_grant(w.active_grant(level="write"))

    purge = w.client.delete(f"/api/files/{w.file.uuid}/purge", headers=headers)

    assert purge.status_code == 403, purge.text
    assert purge.json()["detail"]["code"] == "support_grant_action_not_permitted"
    assert _trash_state(w.db, w.file) == before
    assert _outbox_count(w.db) == outbox


def test_a_write_grant_cannot_empty_the_trash(support_world):
    w = support_world
    trash_service.trash_files(w.db, [w.file], actor=w.owner, request=None, bypass=None)
    before, outbox = _trash_state(w.db, w.file), _outbox_count(w.db)
    headers = w.with_grant(w.active_grant(level="write"))

    empty = w.client.post("/api/files/trash/empty", headers=headers)

    assert empty.status_code == 403, empty.text
    assert empty.json()["detail"]["code"] == "support_grant_action_not_permitted"
    assert _trash_state(w.db, w.file) == before
    assert _outbox_count(w.db) == outbox
