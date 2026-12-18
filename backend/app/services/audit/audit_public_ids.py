"""Audit events leave the server with public uuids, never the integer keys they were stored with.

An audit document records ``user_id``, ``target_user_id`` and ``organization_id`` as integers,
and the audit index is append-only, so the stored shape cannot be rewritten. Every read surface
(the list and the export, for the platform and for an organization) passes its events through
``with_public_ids`` last: each integer is replaced by ``user_uuid`` / ``target_user_uuid`` /
``organization_uuid`` (``None`` when the row is gone), in two set-based queries per page.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.services.audit.audit_id_queries import organization_uuids_for_ids
from app.services.audit.audit_id_queries import user_uuids_for_ids

#: ``(stored integer field, public field)`` for the user keys an event carries.
_USER_FIELDS = (("user_id", "user_uuid"), ("target_user_id", "target_user_uuid"))
_ORG_FIELD = ("organization_id", "organization_uuid")

#: The public fields an export writes where the stored ones were.
PUBLIC_ID_COLUMNS = ("user_uuid", "target_user_uuid", "organization_uuid")


def _int_or_none(value: Any) -> int | None:
    try:
        return None if value is None or isinstance(value, bool) else int(value)
    except (TypeError, ValueError):
        return None


def with_public_ids(db: Session, logs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Copies of ``logs`` whose integer keys are replaced by the rows' uuids."""
    user_ids = {
        key
        for log in logs
        for stored, _ in _USER_FIELDS
        if (key := _int_or_none(log.get(stored))) is not None
    }
    org_ids = {key for log in logs if (key := _int_or_none(log.get(_ORG_FIELD[0]))) is not None}
    users = user_uuids_for_ids(db, user_ids)
    orgs = organization_uuids_for_ids(db, org_ids)

    mapped = []
    for log in logs:
        row = {
            k: v for k, v in log.items() if k not in ("user_id", "target_user_id", _ORG_FIELD[0])
        }
        for stored, public in _USER_FIELDS:
            key = _int_or_none(log.get(stored))
            row[public] = users.get(key) if key is not None else None
        org_key = _int_or_none(log.get(_ORG_FIELD[0]))
        row[_ORG_FIELD[1]] = orgs.get(org_key) if org_key is not None else None
        mapped.append(row)
    return mapped
