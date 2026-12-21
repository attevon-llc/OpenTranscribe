"""The stuck listing's in-query visibility is the per-file rule of the read surfaces.

The listing used to load each stuck file one by one and drop what the rule refused: the platform
role (``PlatformBypass.allows``) reaches a file by its tenant; anyone else sees only their own
file inside the active tenant; and ``file_availability.is_unavailable`` hides a trashed file from
everyone and a quarantined one from whoever the platform role did not reach. The listing now
filters in the statement (``stuck_file_queries.readable_by`` over ``PlatformBypass.reach_criterion``).
Every relation below is checked both ways over the same rows, so the SQL cannot drift from the
per-file rule. Over ``support_world`` (real grants, real use rows): a plain owner, a platform admin
in single mode, one in multi mode with no grant, with an organization grant and with a personal
grant, and an ordinary account carrying an organization grant (which must reach nothing); each in
every tenant. Two accounts own files in every tenant, normal, quarantined and trashed, so the admin's
own-file arm is exercised beside the grant arm.
"""

from __future__ import annotations

import uuid
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.support_access import SupportAccessGrant
from app.services.access.platform_access import TenancyMode
from app.services.access.platform_bypass import PlatformBypass
from app.services.access.platform_bypass import SupportGrantView
from app.services.files.file_availability import is_unavailable
from app.services.jobs import stuck_file_queries

pytestmark = pytest.mark.unit


def _file(db, owner, org_id, *, quarantined: bool = False, trashed: bool = False) -> MediaFile:
    now = datetime.now(UTC)
    row = MediaFile(
        uuid=uuid.uuid4(),
        filename="parity.wav",
        storage_path=f"parity/{uuid.uuid4()}.wav",
        content_type="audio/wav",
        file_size=1,
        user_id=owner.id,
        organization_id=org_id,
        status=FileStatus.ERROR,
        is_quarantined=quarantined,
        deleted_at=now if trashed else None,
        purge_after=now + timedelta(days=30) if trashed else None,
        trash_origin="user" if trashed else None,
    )
    db.add(row)
    db.commit()
    return row


def _view(row: SupportAccessGrant) -> SupportGrantView:
    assert row.expires_at is not None
    return SupportGrantView(
        id=int(row.id),
        uuid=str(row.uuid),
        organization_id=row.organization_id,
        subject_user_id=row.subject_user_id,
        access_level="read",
        grant_mode="approved",
        expires_at=row.expires_at,
    )


def _per_file(files, user_id, bypass, org) -> set[int]:
    """The rule, written per file with the real ``allows`` and the real availability rule."""
    seen: set[int] = set()
    for f in files:
        reached = bypass.allows(
            org_id=f.organization_id,
            owner_id=f.user_id,
            need="read",
            resource_type="media_file",
            resource_uuid=str(f.uuid),
        )
        owned = f.user_id == user_id and f.organization_id == org
        if (reached or owned) and not is_unavailable(f, platform_reached=reached):
            seen.add(f.id)
    return seen


def test_the_statement_and_the_per_file_rule_agree_for_every_caller(support_world):
    w = support_world
    db = w.db
    org_grant = _view(w.row(w.active_grant()))
    personal = w.request(subject_user_uuid=str(w.owner.uuid))
    w.client.post(
        f"/api/users/me/support-access/{personal['uuid']}/approve",
        headers=w.owner_headers,
        json={},
    )
    personal_grant = _view(w.row(personal["uuid"]))
    assert org_grant.organization_id == w.org.id and personal_grant.subject_user_id == w.owner.id

    files = []
    for owner in (w.owner, w.admin):
        for org in (None, w.org.id, w.other_org.id):
            files += [
                _file(db, owner, org),
                _file(db, owner, org, quarantined=True),
                _file(db, owner, org, trashed=True),
            ]
    ids = [f.id for f in files]

    def multi(user, grant=None):
        return PlatformBypass(user=user, mode=TenancyMode.MULTI, grant=grant)

    callers = {
        "plain": (w.owner, PlatformBypass.none()),
        "single-admin": (w.admin, PlatformBypass(user=w.admin, mode=TenancyMode.SINGLE)),
        "multi-admin-no-grant": (w.admin, multi(w.admin)),
        "multi-org-grant": (w.admin, multi(w.admin, org_grant)),
        "multi-personal-grant": (w.admin, multi(w.admin, personal_grant)),
        "non-admin-carrying-an-org-grant": (w.owner, multi(w.owner, org_grant)),
    }
    for name, (user, bypass) in callers.items():
        for org in (None, w.org.id, w.other_org.id):
            expected = _per_file(files, user.id, bypass, org)
            readable = stuck_file_queries.readable_by(bypass, user.id, org)
            got = {
                row.id
                for row in db.query(MediaFile.id).filter(MediaFile.id.in_(ids), readable).all()
            }
            assert got == expected, f"{name} in org {org}: {sorted(got ^ expected)}"
            assert expected, f"control: {name} in org {org} reads something"
