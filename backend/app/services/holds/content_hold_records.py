"""The administrator's record of content holds (``HoldOut``) and the platform's lookups.

Both hold screens show the same record: the organization admin's (``/org-admin/holds``) and the
instance admin's (``/admin/holds``, platform holds placed without a takedown). They differ only
in how a person is named (``labels``: an organization names its own members; the platform names
any account) and in how a target is found (an organization resolves inside its own tenant, the
platform across every tenant), so the record is built here once.

The record carries the hold's ``reason`` and ``matter_ref``: it is for the administrators of the
hold's authority only, and is never put in an audit event, a socket message or a file response.
"""

from __future__ import annotations

from collections.abc import Iterable
from collections.abc import Mapping

from sqlalchemy.orm import Session

from app.models.content_hold import ContentHold
from app.schemas.content_hold import HeldFile
from app.schemas.content_hold import HoldOut
from app.services.holds.content_hold_queries import covered_files_by_hold
from app.services.holds.content_hold_queries import file_counts
from app.services.holds.content_hold_queries import organization_uuids
from app.services.holds.content_hold_queries import tenant_ids_of_files


def hold_records(
    db: Session,
    rows: Iterable[ContentHold],
    labels: Mapping[int, str],
    *,
    with_files: bool = False,
) -> list[HoldOut]:
    """``HoldOut`` for each hold; ``labels`` names the people who placed and released them."""
    rows = list(rows)
    if not rows:
        return []
    ids = [h.id for h in rows]
    counts = file_counts(db, ids)
    org_ids = {int(h.organization_id) for h in rows if h.organization_id is not None}
    org_uuids = organization_uuids(db, org_ids) if org_ids else {}
    listed = covered_files_by_hold(db, ids) if with_files else {}
    out: list[HoldOut] = []
    for hold in rows:
        files = (
            [
                HeldFile(uuid=f.uuid, title=f.title, filename=f.filename)
                for f in listed.get(int(hold.id), [])
            ]
            if with_files
            else None
        )
        collection = hold.collection
        out.append(
            HoldOut(
                uuid=hold.uuid,
                authority=hold.authority,
                organization_uuid=org_uuids.get(int(hold.organization_id))
                if hold.organization_id is not None
                else None,
                scope=hold.scope,
                collection_uuid=collection.uuid if collection is not None else None,
                collection_name=collection.name if collection is not None else None,
                matter_ref=hold.matter_ref,
                reason=hold.reason,
                placed_at=hold.placed_at,
                placed_by_display=labels.get(int(hold.placed_by_user_id))
                if hold.placed_by_user_id is not None
                else None,
                released_at=hold.released_at,
                released_by_display=labels.get(int(hold.released_by_user_id))
                if hold.released_by_user_id is not None
                else None,
                release_reason=hold.release_reason,
                active=hold.released_at is None,
                file_count=counts.get(int(hold.id), 0),
                files=files,
            )
        )
    return out


def people_of(rows: Iterable[ContentHold]) -> set[int]:
    """The accounts that placed or released ``rows``."""
    return {
        int(i) for h in rows for i in (h.placed_by_user_id, h.released_by_user_id) if i is not None
    }


def tenants_of(db: Session, rows: Iterable[ContentHold]) -> set[int]:
    """The organizations whose files or collections ``rows`` name, for the metadata audit."""
    holds = list(rows)
    if not holds:
        return set()
    ids = [h.id for h in holds]
    named = tenant_ids_of_files(db, ids)
    named.extend(h.collection.organization_id for h in holds if h.collection is not None)
    return {int(o) for o in named if o is not None}
