"""Reading support-access grants: serialization, filtered lists and the use log (#1122)."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC
from datetime import datetime
from datetime import timedelta

from sqlalchemy import ColumnElement
from sqlalchemy import and_
from sqlalchemy import not_
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.constants.access import SUPPORT_ACCESS_PENDING_EXPIRY_HOURS
from app.db.keyset import Keyset
from app.db.keyset import split_page
from app.models.organization import Organization
from app.models.support_access import SupportAccessGrant
from app.models.support_access import SupportAccessUse
from app.models.user import User
from app.schemas.support_access import GrantPage
from app.schemas.support_access import OrgRef
from app.schemas.support_access import SupportGrantOut
from app.schemas.support_access import SupportGrantUseOut
from app.schemas.support_access import UsePage
from app.schemas.support_access import UserRef
from app.services.access.support_access_service import compute_status
from app.services.access.support_access_service import pending_expires_at
from app.utils.sql_like import escape_like
from app.utils.uuid_parse import parse_uuid_or_none

STATUSES = ("pending", "active", "denied", "expired", "revoked", "lapsed")


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return (value if value.tzinfo is not None else value.replace(tzinfo=UTC)).astimezone(UTC)


def _user_ref(user: User | None) -> UserRef | None:
    if user is None:
        return None
    return UserRef(uuid=str(user.uuid), full_name=user.full_name, email=str(user.email))


def _user_by_id(users: dict[int, User], user_id: int | None) -> UserRef | None:
    return _user_ref(users.get(user_id)) if user_id is not None else None


def _org_ref(org: Organization | None) -> OrgRef | None:
    if org is None:
        return None
    return OrgRef(uuid=str(org.uuid), name=str(org.name), slug=org.slug)


def to_outs(db: Session, grants: Iterable[SupportAccessGrant]) -> list[SupportGrantOut]:
    """Serialize grants with their related users and organizations loaded in two queries."""
    rows = list(grants)
    user_ids = {
        uid
        for g in rows
        for uid in (
            g.grantee_user_id,
            g.subject_user_id,
            g.decided_by_user_id,
            g.revoked_by_user_id,
        )
        if uid is not None
    }
    org_ids = {g.organization_id for g in rows if g.organization_id is not None}
    users = (
        {u.id: u for u in db.query(User).filter(User.id.in_(user_ids)).all()} if user_ids else {}
    )
    orgs = (
        {o.id: o for o in db.query(Organization).filter(Organization.id.in_(org_ids)).all()}
        if org_ids
        else {}
    )
    now = datetime.now(UTC)
    out: list[SupportGrantOut] = []
    for g in rows:
        state = compute_status(g, now)
        # model_validate (not keyword construction): the Literal fields are checked at
        # runtime, which is the right place to catch a stray value in a CHECK-constrained column.
        out.append(
            SupportGrantOut.model_validate(
                {
                    "uuid": str(g.uuid),
                    "status": state,
                    "target_kind": g.target_kind,
                    "grant_mode": g.grant_mode,
                    "access_level": g.access_level,
                    "organization": _org_ref(orgs.get(g.organization_id))
                    if g.organization_id
                    else None,
                    "subject_user": _user_by_id(users, g.subject_user_id),
                    "grantee": _user_by_id(users, g.grantee_user_id),
                    "reason": g.reason,
                    "ticket_ref": g.ticket_ref,
                    "requested_duration_minutes": g.requested_duration_minutes,
                    "requested_at": _utc(g.requested_at),
                    "pending_expires_at": _utc(pending_expires_at(g))
                    if state == "pending"
                    else None,
                    "decided_by": _user_by_id(users, g.decided_by_user_id),
                    "decided_at": _utc(g.decided_at),
                    "starts_at": _utc(g.starts_at),
                    "expires_at": _utc(g.expires_at),
                    "revoked_by": _user_by_id(users, g.revoked_by_user_id),
                    "revoked_at": _utc(g.revoked_at),
                }
            )
        )
    return out


def to_out(db: Session, grant: SupportAccessGrant) -> SupportGrantOut:
    """Serialise a support-access grant, resolving its related names."""
    return to_outs(db, [grant])[0]


def _status_clause(state: str, now: datetime) -> ColumnElement[bool]:
    """SQL twin of ``compute_status``; the list filter runs in the database."""
    g = SupportAccessGrant
    approved_like = or_(g.decision == "approved", g.grant_mode == "break_glass")
    cutoff = now - timedelta(hours=SUPPORT_ACCESS_PENDING_EXPIRY_HOURS)
    live = g.revoked_at.is_(None)
    undecided = and_(live, g.decision.is_(None), g.grant_mode == "approved")
    pending = and_(undecided, g.requested_at > cutoff)
    if state == "history":
        # Every state but pending: the tenant's History list. Filtering pending out in the
        # client left pages that were all pending empty while next_cursor still pointed on, so
        # the panel showed "No past requests." beside a Load more that added nothing.
        return not_(pending)
    if state == "revoked":
        return g.revoked_at.is_not(None)
    if state == "denied":
        return and_(live, g.decision == "denied")
    if state == "active":
        return and_(live, approved_like, g.starts_at <= now, g.expires_at > now)
    if state == "expired":
        return and_(live, approved_like, g.expires_at <= now)
    if state == "lapsed":
        return and_(undecided, g.requested_at <= cutoff)
    return pending


#: Newest request first; ``id`` breaks a tie between two requests made in one instant.
GRANT_KEYSET = Keyset([SupportAccessGrant.requested_at, SupportAccessGrant.id], ["desc", "desc"])
#: Newest use first, by the same rule.
USE_KEYSET = Keyset([SupportAccessUse.occurred_at, SupportAccessUse.id], ["desc", "desc"])


def list_grants(
    db: Session,
    *,
    where: list,
    status_filter: str | None,
    limit: int,
    cursor: str | None,
) -> GrantPage:
    """A keyset page of grants matching ``where``, newest request first, optionally by status.

    Raises:
        InvalidCursorError: ``cursor`` is not a grant-list cursor (the API answers 422).
    """
    now = datetime.now(UTC)
    query = db.query(SupportAccessGrant).filter(*where)
    if status_filter:
        query = query.filter(_status_clause(status_filter, now))
    values = GRANT_KEYSET.parse(cursor)
    if values is not None:
        query = query.filter(GRANT_KEYSET.predicate(values))
    rows = query.order_by(*GRANT_KEYSET.order_by()).limit(limit + 1).all()
    page, next_cursor = split_page(rows, limit, GRANT_KEYSET)
    return GrantPage(items=to_outs(db, page), limit=limit, next_cursor=next_cursor, server_time=now)


def list_uses(db: Session, grant: SupportAccessGrant, *, limit: int, cursor: str | None) -> UsePage:
    """A keyset page of the grant's use rows, newest first.

    Raises:
        InvalidCursorError: ``cursor`` is not a use-log cursor (the API answers 422).
    """
    query = db.query(SupportAccessUse).filter(SupportAccessUse.grant_id == grant.id)
    values = USE_KEYSET.parse(cursor)
    if values is not None:
        query = query.filter(USE_KEYSET.predicate(values))
    rows = query.order_by(*USE_KEYSET.order_by()).limit(limit + 1).all()
    page, next_cursor = split_page(rows, limit, USE_KEYSET)
    items = [
        SupportGrantUseOut.model_validate(
            {
                "occurred_at": _utc(u.occurred_at),
                "method": u.method,
                "route": u.route,
                "resource_type": u.resource_type,
                "resource_uuid": str(u.resource_uuid) if u.resource_uuid else None,
                "need": u.need,
            }
        )
        for u in page
    ]
    return UsePage(items=items, limit=limit, next_cursor=next_cursor, server_time=datetime.now(UTC))


def find_grant(db: Session, grant_uuid: str) -> SupportAccessGrant | None:
    """The grant with this uuid, or ``None`` for an unknown or malformed uuid."""
    parsed = parse_uuid_or_none(grant_uuid)
    if parsed is None:
        return None
    return db.query(SupportAccessGrant).filter(SupportAccessGrant.uuid == parsed).first()


def search_active_organizations(db: Session, q: str | None, limit: int) -> list[Organization]:
    """Active organizations whose name contains ``q`` (all of them when blank), by name."""
    query = db.query(Organization).filter(Organization.is_active.is_(True))
    if q:
        like = f"%{escape_like(q)}%"
        query = query.filter(Organization.name.ilike(like, escape="\\"))
    return query.order_by(Organization.name, Organization.id).limit(limit).all()
