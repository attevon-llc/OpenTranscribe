"""``GET /files/management/stuck`` under a support-access grant: who is listed, and what is recorded.

The listing filters in SQL (``PlatformBypass.reach_criterion``) and then asks ``allows`` about each
file it would return, which writes the use row. Over ``support_world`` (two organizations, one
owner with stuck files in each and in the personal workspace): an organization grant lists exactly
that organization's files, quarantined ones included and trashed ones never, with one resource use
row per returned file and none for any other; a personal grant lists only that person's org-less
files; and when a use row cannot be written the file is dropped, never shown unrecorded.
"""

from __future__ import annotations

from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest
from fixtures.media_rows import add_media_file

from app.core.enums import FileStatus
from app.models.support_access import SupportAccessUse
from app.services.access import support_access_service

pytestmark = pytest.mark.unit

_STUCK = "/api/files/management/stuck"


def _stuck(db, owner, org_id, *, quarantined: bool = False, trashed: bool = False):
    now = datetime.now(UTC)
    return add_media_file(
        db,
        owner.id,
        prefix="stuck",
        organization_id=org_id,
        status=FileStatus.ERROR,
        is_quarantined=quarantined,
        deleted_at=now if trashed else None,
        purge_after=now + timedelta(days=30) if trashed else None,
        trash_origin="user" if trashed else None,
    )


def _listed(w, grant_uuid: str) -> set[str]:
    response = w.client.get(_STUCK, params={"limit": 100}, headers=w.with_grant(grant_uuid))
    assert response.status_code == 200, response.text
    return {row["uuid"] for row in response.json()["stuck_files"]}


def _resource_uses(w, grant_uuid: str) -> list[str]:
    grant = w.row(grant_uuid)
    rows = (
        w.db.query(SupportAccessUse)
        .filter(
            SupportAccessUse.grant_id == grant.id, SupportAccessUse.resource_type == "media_file"
        )
        .all()
    )
    return sorted(str(r.resource_uuid) for r in rows)


@pytest.fixture
def stuck_world(support_world):
    w = support_world
    w.org_a_files = [
        _stuck(w.db, w.owner, w.org.id),
        _stuck(w.db, w.owner, w.org.id, quarantined=True),
    ]
    w.org_a_trashed = _stuck(w.db, w.owner, w.org.id, trashed=True)
    w.org_b_file = _stuck(w.db, w.owner, w.other_org.id)
    w.personal_stuck = _stuck(w.db, w.owner, None)
    return w


def test_an_organization_grant_lists_that_organizations_files_and_records_each(stuck_world):
    w = stuck_world
    grant_uuid = w.active_grant()

    listed = _listed(w, grant_uuid)

    expected = {str(f.uuid) for f in w.org_a_files}
    assert listed == expected, "exactly the organization's available files, quarantined included"
    assert _resource_uses(w, grant_uuid) == sorted(expected), "one use row per returned file"
    others = {str(w.org_b_file.uuid), str(w.personal_stuck.uuid), str(w.org_a_trashed.uuid)}
    assert not others & set(_resource_uses(w, grant_uuid)), "nothing recorded for any other file"


def test_without_a_grant_a_platform_admin_lists_nothing_of_the_tenants(stuck_world):
    w = stuck_world
    response = w.client.get(_STUCK, params={"limit": 100}, headers=w.admin_headers)
    assert response.status_code == 200, response.text
    assert response.json()["stuck_files"] == []


def test_a_personal_grant_lists_only_that_persons_org_less_files(stuck_world):
    w = stuck_world
    grant = w.request(subject_user_uuid=str(w.owner.uuid))
    w.client.post(
        f"/api/users/me/support-access/{grant['uuid']}/approve", headers=w.owner_headers, json={}
    )

    listed = _listed(w, grant["uuid"])

    assert listed == {str(w.personal_stuck.uuid)}
    assert _resource_uses(w, grant["uuid"]) == [str(w.personal_stuck.uuid)]


def test_a_file_whose_use_row_cannot_be_written_is_dropped_not_shown(stuck_world, monkeypatch):
    w = stuck_world
    grant_uuid = w.active_grant()
    recorded = support_access_service.record_use

    def fails_for_files(grant, **fields):
        if fields.get("resource_type") == "media_file":
            raise support_access_service.coded_error(
                503, "support_access_audit_unavailable", "Support access audit is unavailable."
            )
        return recorded(grant, **fields)

    monkeypatch.setattr(support_access_service, "record_use", fails_for_files)

    assert _listed(w, grant_uuid) == set(), "no file is shown whose use was not recorded"
    assert _resource_uses(w, grant_uuid) == []
