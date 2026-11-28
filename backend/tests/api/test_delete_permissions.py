"""Permanent-delete permission matrix (issue #1103).

Delete is its own right, not "editor": the file's owner, an ``org:admin`` of the
file's organization, or a platform admin. Before the fix every delete path
resolved the file with ``min_permission="editor"``, so an editor share grant let
a non-owner destroy the file, and an org admin could not delete a member's file.

Since issue #1101 a delete moves the file to the trash, so "deleted" below means "no longer
live". Covers the single route (``DELETE /api/files/{uuid}``) and the bulk route
(``POST /api/files/management/bulk-action`` with ``action=delete``), which must
report a per-file ``FORBIDDEN`` result instead of aborting the batch.
"""

from __future__ import annotations

from dataclasses import dataclass
from unittest.mock import patch

import pytest
from fixtures.media_rows import add_collection_share
from fixtures.media_rows import add_media_file
from fixtures.media_rows import add_organization

from app.models.media import MediaFile

BULK = "/api/files/management/bulk-action"


def _file(db, owner, organization_id: int | None = None) -> MediaFile:
    row: MediaFile = add_media_file(
        db, owner.id, prefix="delete_perm", organization_id=organization_id
    )
    return row


def _live(db, media_file) -> bool:
    """Not deleted: the row is there and not in the trash (a delete trashes since #1101)."""
    db.expire_all()
    row = db.get(MediaFile, media_file.id)
    return row is not None and row.deleted_at is None


@dataclass(frozen=True)
class Deleter:
    """Who asks to delete a file the owner holds, and where each of them stands."""

    name: str
    caller: str = "guest"  # "owner" or "guest": which actor sends the request
    file_in_org: bool = True
    caller_org: str | None = None  # None: personal scope; "same" or "other" organization
    org_role: str | None = None
    share: str | None = None  # permission the owner granted the caller, if any
    allowed: bool = False

    def __str__(self) -> str:
        return self.name


DELETERS = [
    Deleter("editor-share", file_in_org=False, share="editor"),
    Deleter(
        "org-member-with-editor-share", caller_org="same", org_role="org:member", share="editor"
    ),
    Deleter("org-admin-of-other-org", caller_org="other", org_role="org:admin"),
    Deleter(
        "org-admin-vs-personal-file",
        file_in_org=False,
        caller_org="same",
        org_role="org:admin",
        share="editor",
    ),
    Deleter("owner-personal", caller="owner", file_in_org=False, allowed=True),
    Deleter(
        "owner-org-member", caller="owner", caller_org="same", org_role="org:member", allowed=True
    ),
    Deleter("org-admin-of-same-org", caller_org="same", org_role="org:admin", allowed=True),
]


def _stage(deleter: Deleter, as_owner, as_guest, org_context):
    """Seed the file and the caller's organization stance; return (actor, file)."""
    db = as_owner.db
    org = add_organization(db, "delete-perm")
    media_file = _file(db, as_owner.user, org.id if deleter.file_in_org else None)
    if deleter.share:
        add_collection_share(db, as_owner.user, media_file, as_guest.user, permission=deleter.share)
    actor = as_owner if deleter.caller == "owner" else as_guest
    if deleter.caller_org:
        caller_org = org if deleter.caller_org == "same" else add_organization(db, "delete-perm")
        org_context(org_id=caller_org.id, org_role=deleter.org_role, only_for=actor.user.id)
    return actor, media_file


def _bulk_delete(actor, *uuids):
    return actor.post(BULK, json={"action": "delete", "file_uuids": [str(u) for u in uuids]})


@pytest.mark.parametrize("deleter", DELETERS, ids=str)
def test_single_delete_follows_the_deleter_rule(deleter, as_owner, as_guest, org_context):
    actor, media_file = _stage(deleter, as_owner, as_guest, org_context)

    response = actor.delete(f"/api/files/{media_file.uuid}")

    assert response.status_code == (204 if deleter.allowed else 403), response.text
    assert _live(actor.db, media_file) is (not deleter.allowed)


# The bulk route reports FORBIDDEN only for a file the caller can see; an organization admin of
# an unrelated organization is covered by the single route, which refuses with 403 either way.
BULK_DELETERS = [
    d for d in DELETERS if d.share or d.allowed or d.name.startswith("org-admin-of-same")
]


@pytest.mark.parametrize("deleter", BULK_DELETERS, ids=str)
def test_bulk_delete_follows_the_same_rule(deleter, as_owner, as_guest, org_context):
    actor, media_file = _stage(deleter, as_owner, as_guest, org_context)

    response = _bulk_delete(actor, media_file.uuid)

    assert response.status_code == 200, response.text
    result = response.json()[0]
    assert result["success"] is deleter.allowed, result
    if not deleter.allowed:
        assert result["error"] == "FORBIDDEN"
    assert _live(actor.db, media_file) is (not deleter.allowed)


def test_platform_admin_can_delete(client, admin_token_headers, normal_user, db_session):
    media_file = _file(db_session, normal_user)

    response = client.delete(f"/api/files/{media_file.uuid}", headers=admin_token_headers)

    assert response.status_code == 204
    assert not _live(db_session, media_file)


def test_a_refused_editor_delete_is_audited_and_names_the_owner(as_owner, as_guest):
    media_file = _file(as_owner.db, as_owner.user)
    add_collection_share(as_owner.db, as_owner.user, media_file, as_guest.user, permission="editor")

    with patch("app.auth.audit.audit_logger.log") as audit:
        response = as_guest.delete(f"/api/files/{media_file.uuid}")

    assert response.status_code == 403
    assert "owner" in response.json()["detail"]
    assert "file.delete.denied" in [c.args[0] for c in audit.call_args_list]


def test_editor_share_keeps_edit_rights(as_owner, as_guest):
    """Losing delete must not cost the editor anything else."""
    media_file = _file(as_owner.db, as_owner.user)
    add_collection_share(as_owner.db, as_owner.user, media_file, as_guest.user, permission="editor")

    response = as_guest.put(f"/api/files/{media_file.uuid}", json={"title": "edited by editor"})

    assert response.status_code == 200


def test_bulk_delete_reports_forbidden_per_file(as_owner, as_guest):
    """Mixed batch: own file deleted, editor-shared file refused, batch not aborted."""
    own = _file(as_owner.db, as_guest.user)
    shared = _file(as_owner.db, as_owner.user)
    add_collection_share(as_owner.db, as_owner.user, shared, as_guest.user, permission="editor")

    response = _bulk_delete(as_guest, shared.uuid, own.uuid)

    assert response.status_code == 200
    results = {r["file_uuid"]: r for r in response.json()}
    assert (results[str(shared.uuid)]["success"], results[str(shared.uuid)]["error"]) == (
        False,
        "FORBIDDEN",
    )
    assert results[str(own.uuid)]["success"] is True
    assert _live(as_owner.db, shared)
    assert not _live(as_owner.db, own)


@pytest.mark.parametrize("org_role", ["org:member", None])
def test_bulk_delete_non_admin_member_forbidden(org_role, as_owner, as_guest, org_context):
    deleter = Deleter("member", caller_org="same", org_role=org_role, share="editor")
    actor, media_file = _stage(deleter, as_owner, as_guest, org_context)

    response = _bulk_delete(actor, media_file.uuid)

    assert response.status_code == 200
    assert response.json()[0]["error"] == "FORBIDDEN"
    assert _live(actor.db, media_file)


def test_gallery_list_reports_can_delete(as_owner, as_guest):
    own = _file(as_owner.db, as_guest.user)
    shared = _file(as_owner.db, as_owner.user)
    add_collection_share(as_owner.db, as_owner.user, shared, as_guest.user, permission="editor")

    response = as_guest.get("/api/files?ownership=all&page_size=100")

    assert response.status_code == 200
    by_uuid = {item["uuid"]: item for item in response.json()["items"]}
    assert by_uuid[str(own.uuid)]["can_delete"] is True
    assert by_uuid[str(shared.uuid)]["can_delete"] is False
