"""The stuck listing's in-query visibility is the per-file rule of the read surfaces.

The listing used to load each stuck file one by one and drop what the rule refused: a trashed file
is nobody's; the platform role (``PlatformBypass.allows``) reaches a file by its tenant and then
also sees it while quarantined; anyone else sees only their own file inside the active tenant, and
not while it is quarantined. It now filters in the statement (``stuck_file_queries.readable_by`` over
``PlatformBypass.reach_criterion``). Every relation below is checked both ways over the same rows,
so the SQL cannot drift from the per-file rule: a caller in each tenant, with no platform role, an
admin in single mode, an admin in multi mode with no grant, with an organization grant and with a
personal grant, over files owned, foreign, org-stamped, quarantined and trashed.
"""

from __future__ import annotations

import uuid
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.services.access import support_access_service
from app.services.access.platform_access import TenancyMode
from app.services.access.platform_bypass import PlatformBypass
from app.services.access.platform_bypass import SupportGrantView
from app.services.jobs import stuck_file_queries
from tests.fixtures.tag_world import make_org
from tests.fixtures.tag_world import make_user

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


def _grant(*, org_id: int | None, subject_user_id: int | None) -> SupportGrantView:
    return SupportGrantView(
        id=1,
        uuid=str(uuid.uuid4()),
        organization_id=org_id,
        subject_user_id=subject_user_id,
        access_level="read",
        grant_mode="approved",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )


def _per_file(files, user_id, bypass, org) -> set[int]:
    """The rule, written out per file in Python with the real ``allows`` as the platform half."""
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
        if f.deleted_at is not None or not (reached or owned):
            continue
        if f.is_quarantined and not reached:
            continue
        seen.add(f.id)
    return seen


def test_the_statement_and_the_per_file_rule_agree_for_every_caller(db_session, monkeypatch):
    monkeypatch.setattr(support_access_service, "record_use", lambda *a, **k: None)
    db = db_session
    org_a, org_b = make_org(db, "A"), make_org(db, "B")
    alice, bob, root = make_user(db, "alice"), make_user(db, "bob"), make_user(db, "root")
    root.role = "admin"
    db.commit()
    files = []
    for owner in (alice, bob):
        for org in (None, org_a.id, org_b.id):
            files += [
                _file(db, owner, org),
                _file(db, owner, org, quarantined=True),
                _file(db, owner, org, trashed=True),
            ]
    ids = [f.id for f in files]

    def bypass(user, mode, grant=None, caller_org=None):
        return PlatformBypass(user=user, mode=mode, grant=grant, caller_org_id=caller_org)

    callers = {
        "plain": (alice, PlatformBypass.none()),
        "single-admin": (root, bypass(root, TenancyMode.SINGLE)),
        "multi-admin-no-grant": (root, bypass(root, TenancyMode.MULTI)),
        "multi-org-grant": (
            root,
            bypass(root, TenancyMode.MULTI, _grant(org_id=org_a.id, subject_user_id=None)),
        ),
        "multi-personal-grant": (
            root,
            bypass(root, TenancyMode.MULTI, _grant(org_id=None, subject_user_id=bob.id)),
        ),
        "non-admin-with-a-grant-shaped-bypass": (alice, bypass(alice, TenancyMode.MULTI)),
    }
    for name, (user, by) in callers.items():
        for org in (None, org_a.id, org_b.id):
            expected = _per_file(files, user.id, by, org)
            readable = stuck_file_queries.readable_by(by, user.id, org)
            got = {
                row.id
                for row in db.query(MediaFile.id).filter(MediaFile.id.in_(ids), readable).all()
            }
            assert got == expected, f"{name} in org {org}: {sorted(got ^ expected)}"
            if name in ("plain", "single-admin"):
                assert expected, f"control: {name} in org {org} reads something"
