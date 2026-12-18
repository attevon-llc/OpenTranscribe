"""The SQL of the permission rule: every per-request permission and collection-visibility read.

``permission_service`` (files, profiles) and ``collection_visibility`` (collections) decide who
may do what; the statements they decide with live here, in the repository layer, so each one is
plan-tested (``tests/unit/test_permission_query_plans.py``) and none hides in a service. These
run on most requests. None of them commits.

A rank is an integer: 0 none, 1 viewer, 2 editor, 3 owner (``permission_service``'s
``PERMISSION_LEVELS``). The services turn ranks into names.
"""

from __future__ import annotations

from collections.abc import Iterable
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement
from sqlalchemy import Select
from sqlalchemy import Subquery
from sqlalchemy import and_
from sqlalchemy import case
from sqlalchemy import exists
from sqlalchemy import func
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy import union
from sqlalchemy import union_all
from sqlalchemy.orm import Session

from app.core.enums import CollectionVisibility
from app.core.tenancy import UNSCOPED
from app.core.tenancy import OrgScope
from app.core.tenancy import _Unscoped
from app.models.collection import Collection
from app.models.collection import CollectionMember
from app.models.erasure import ErasureLedgerEntry
from app.models.group import UserGroupMember
from app.models.media import MediaFile
from app.models.organization import OrganizationMembership
from app.models.sharing import CollectionShare
from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile
from app.services.privacy.erasure_ledger_service import owners_pending_removal

#: Membership role that makes a user an owner of every collection of their org.
ORG_ADMIN_ROLE = "org:admin"


def org_scope_pred(column: Any, organization_id: OrgScope) -> Any:
    """NULL-safe tenant equality on ``column`` (``None`` for ``UNSCOPED`` = no gate).

    An int keeps rows of that org, ``None`` keeps org-less (personal) rows — the
    same default-deny rule as ``tenant_scope.context_scope_criterion``. A plain ``column == None``
    would compile to ``= NULL`` and match nothing, hence the explicit ``IS NULL``.
    """
    if isinstance(organization_id, _Unscoped):
        return None
    if organization_id is None:
        return column.is_(None)
    return column == organization_id


def file_ids_in_scope(organization_id: OrgScope) -> Any:
    """``SELECT media_file.id`` for the files of one tenant (all files if UNSCOPED)."""
    stmt = select(MediaFile.id)
    pred = org_scope_pred(MediaFile.organization_id, organization_id)
    return stmt.where(pred) if pred is not None else stmt


def collection_tenant_pred(user_id: int, organization_id: int | None) -> ColumnElement[bool]:
    """The collections that are the caller's own in one tenant (issue #1051).

    In an organization that is every collection of the organization — they
    are shared by the org; in the personal workspace it is the caller's own
    personal collections. Explicitly shared collections are not included.
    """
    if organization_id is not None:
        return Collection.organization_id == organization_id
    return and_(Collection.user_id == user_id, Collection.organization_id.is_(None))


def _user_group_ids(user_id: int) -> Select[Any]:
    return select(UserGroupMember.group_id).where(UserGroupMember.user_id == user_id)


# --- files ----------------------------------------------------------------------------------


def file_owner_and_org(db: Session, file_id: int) -> tuple[int, int | None] | None:
    """``(user_id, organization_id)`` of a file, or ``None`` when it does not exist."""
    row = db.execute(
        select(MediaFile.user_id, MediaFile.organization_id).where(MediaFile.id == file_id)
    ).first()
    return (row[0], row[1]) if row else None


def file_organization_id(db: Session, file_id: int) -> int | None:
    """The file's ``organization_id`` (``None`` for a personal or missing file)."""
    value = db.execute(select(MediaFile.organization_id).where(MediaFile.id == file_id)).scalar()
    return int(value) if value is not None else None


def best_share_rank_on_file(db: Session, file_id: int, user_id: int) -> int:
    """The caller's best share rank (0, 1 viewer, 2 editor) on any collection holding the file."""
    rank = db.execute(
        select(
            func.max(
                case(
                    (CollectionShare.permission == "editor", 2),
                    (CollectionShare.permission == "viewer", 1),
                    else_=0,
                )
            )
        )
        .join(CollectionMember, CollectionMember.collection_id == CollectionShare.collection_id)
        .where(
            CollectionMember.media_file_id == file_id,
            or_(
                CollectionShare.target_user_id == user_id,
                CollectionShare.target_group_id.in_(_user_group_ids(user_id).scalar_subquery()),
            ),
        )
    ).scalar()
    return int(rank or 0)


def owner_pending_removal(db: Session, owner_id: int) -> bool:
    """True while ``owner_id`` is a removed member whose erase is pending (#1104)."""
    found = db.execute(
        owners_pending_removal().where(ErasureLedgerEntry.subject_user_id == owner_id)
    ).first()
    return found is not None


def accessible_file_ids_subquery(
    user_id: int, organization_id: OrgScope, *, among: Select[Any] | None = None
) -> Subquery:
    """``SELECT id`` of every file the caller may read, as a subquery (see ``PermissionService``).

    Owned files, files in collections shared with the caller or a group of theirs (a removed
    member's files hidden while their erase is pending), and files in organization collections
    the caller may see; the tenant gate applies to every branch.

    ``among`` (a ``SELECT`` of file ids, e.g. the files a request named by uuid) keeps every
    branch to those candidates, so checking a handful of picks reads a handful of rows. Without
    it a pick check built the caller's whole readable set (every owned, shared and
    organization file: tens of thousands of rows) to keep five.
    """
    org_pred = org_scope_pred(MediaFile.organization_id, organization_id)

    owned_where = [MediaFile.user_id == user_id]
    if org_pred is not None:
        owned_where.append(org_pred)
    if among is not None:
        owned_where.append(MediaFile.id.in_(among))
    owned = select(MediaFile.id).where(*owned_where)

    share_where: list[Any] = [
        ~exists(
            owners_pending_removal().where(ErasureLedgerEntry.subject_user_id == MediaFile.user_id)
        ),
    ]
    if org_pred is not None:
        share_where.append(org_pred)
    if among is not None:
        share_where.append(CollectionMember.media_file_id.in_(among))

    def _shared(target: ColumnElement[bool]) -> Select[Any]:
        return (
            select(CollectionMember.media_file_id)
            .join(MediaFile, MediaFile.id == CollectionMember.media_file_id)
            .join(CollectionShare, CollectionShare.collection_id == CollectionMember.collection_id)
            .where(target, *share_where)
        )

    # One arm per share target, not ``target_user_id = X OR target_group_id IN (...)``: the
    # OR with a subquery cannot use the share indexes and is estimated at half the shares, so
    # the planner hashed every file of the tenant (7,880 rows for a personal caller) instead
    # of probing the few the shares name (PostgreSQL docs, "Combining Multiple Indexes").
    shared_user = _shared(CollectionShare.target_user_id == user_id)
    shared_group = _shared(CollectionShare.target_group_id.in_(_user_group_ids(user_id)))

    via_org_collection = org_collection_file_ids_stmt(user_id, organization_id)
    if among is not None:
        via_org_collection = via_org_collection.where(CollectionMember.media_file_id.in_(among))
    return union_all(owned, shared_user, shared_group, via_org_collection).subquery()


def users_with_file_access(db: Session, file_id: int) -> list[int]:
    """The owner, every direct share target and every member of a share's group, for a file.

    One statement, however many group shares reach the file. A missing file has no owner and
    no collection membership, so it yields nothing.
    """
    via_collection = CollectionMember.collection_id == CollectionShare.collection_id
    owner = select(MediaFile.user_id).where(MediaFile.id == file_id)
    direct = (
        select(CollectionShare.target_user_id)
        .join(CollectionMember, via_collection)
        .where(
            CollectionMember.media_file_id == file_id,
            CollectionShare.target_type == "user",
            CollectionShare.target_user_id.is_not(None),
        )
    )
    grouped = (
        select(UserGroupMember.user_id)
        .join(CollectionShare, CollectionShare.target_group_id == UserGroupMember.group_id)
        .join(CollectionMember, via_collection)
        .where(CollectionMember.media_file_id == file_id, CollectionShare.target_type == "group")
    )
    rows: Sequence[Any] = db.execute(union(owner, direct, grouped)).scalars().all()
    return [int(uid) for uid in rows]


# --- speaker profiles -----------------------------------------------------------------------


def owned_profile_ids(db: Session, user_id: int, organization_id: OrgScope) -> set[int]:
    """Ids of the caller's own profiles in the tenant (no gate when ``UNSCOPED``)."""
    stmt = select(SpeakerProfile.id).where(SpeakerProfile.user_id == user_id)
    org_pred = org_scope_pred(SpeakerProfile.organization_id, organization_id)
    if org_pred is not None:
        stmt = stmt.where(org_pred)
    return {int(pid) for pid in db.execute(stmt).scalars()}


def shared_profile_ids(db: Session, user_id: int, organization_id: OrgScope) -> set[int]:
    """Ids of profiles with a speaker in a file of a collection shared with the caller.

    A semi-join (``profile.id IN (SELECT speaker.profile_id ...)``) over the speaker /
    collection chain: the old four-table join materialised one row per (speaker, member,
    share) and deduplicated with DISTINCT afterwards (issue #1337, 90 ms mean). The
    ``media_file`` hop added nothing: ``collection_member.media_file_id`` is that file.

    OR-to-UNION: ``target_user_id = X OR target_group_id IN (...)`` cannot use the share
    indexes (PostgreSQL docs, "Combining Multiple Indexes"), so the planner misestimated and
    hashed every profile. Each branch is one indexed predicate.
    """

    def _branch(share_pred: Any) -> Any:
        return (
            select(Speaker.profile_id)
            .join(CollectionMember, CollectionMember.media_file_id == Speaker.media_file_id)
            .join(CollectionShare, CollectionShare.collection_id == CollectionMember.collection_id)
            .where(share_pred)
        )

    reachable = union_all(
        _branch(CollectionShare.target_user_id == user_id),
        _branch(CollectionShare.target_group_id.in_(_user_group_ids(user_id).scalar_subquery())),
    )
    stmt = select(SpeakerProfile.id).where(SpeakerProfile.id.in_(reachable))
    org_pred = org_scope_pred(SpeakerProfile.organization_id, organization_id)
    if org_pred is not None:
        stmt = stmt.where(org_pred)
    return {int(pid) for pid in db.execute(stmt).scalars()}


# --- collection ranks -----------------------------------------------------------------------


def _org_base_rank(user_id: int) -> Any:
    """SQL rank (0 none, 2 editor, 3 owner) a caller holds on a collection by being its tenant.

    Personal collection: its owner. Organization collection: a member of its org (the creator
    and org admins own it, every other member edits it, v422), except that a ``restricted``
    collection gives a plain member nothing (#1275). Explicit shares are NOT part of this rank;
    :func:`_share_rank` adds them. :func:`_org_route_open` states the same rule for the file
    route, which joins the membership instead: change both together.
    """
    role = (
        select(OrganizationMembership.role)
        .where(
            OrganizationMembership.organization_id == Collection.organization_id,
            OrganizationMembership.user_id == user_id,
        )
        .correlate(Collection)
        .scalar_subquery()
    )
    return case(
        (Collection.organization_id.is_(None), case((Collection.user_id == user_id, 3), else_=0)),
        (role.is_(None), 0),
        (role == ORG_ADMIN_ROLE, 3),
        (Collection.user_id == user_id, 3),
        # A restricted collection is not the organization's: a plain member holds nothing on
        # it by membership. Only a share (``_share_rank``) can give them access.
        (Collection.visibility == CollectionVisibility.RESTRICTED.value, 0),
        else_=2,
    )


def _share_rank(user_id: int) -> Any:
    """SQL rank (0 none, 1 viewer, 2 editor) of the caller's best share on a collection."""
    best = (
        select(
            func.max(
                case(
                    (CollectionShare.permission == "editor", 2),
                    (CollectionShare.permission == "viewer", 1),
                    else_=0,
                )
            )
        )
        .where(
            CollectionShare.collection_id == Collection.id,
            or_(
                CollectionShare.target_user_id == user_id,
                CollectionShare.target_group_id.in_(_user_group_ids(user_id)),
            ),
        )
        .correlate(Collection)
        .scalar_subquery()
    )
    return func.coalesce(best, 0)


def _rank(user_id: int) -> ColumnElement[int]:
    return func.greatest(_org_base_rank(user_id), _share_rank(user_id))


def _may_hold_rank_pred(user_id: int) -> ColumnElement[bool]:
    """Index-addressable superset of the rows on which ``_org_base_rank``/``_share_rank`` can be > 0.

    A caller holds a rank only on their own collection, an organization collection of an
    organization they belong to, or one shared with them or a group of theirs. Stating those
    three arms lets PostgreSQL drive the scan from the indexes on ``collection.user_id`` /
    ``organization_id`` / ``collection_share`` instead of evaluating the six correlated
    subplans of the rank CASE against every collection row (issue #1337, measured 29.6 ms mean
    over 2,634 calls). It only narrows candidates: the rank predicate still decides.
    """
    # A UNION of id selects, not an OR of IN-subqueries: PostgreSQL cannot BitmapOr an OR that
    # holds a subquery, but it plans a top-level ``IN (subquery)`` as a semi-join driven by
    # each arm's index.
    return Collection.id.in_(
        select(Collection.id)
        .where(Collection.user_id == user_id)
        .union(
            select(Collection.id).where(
                Collection.organization_id.in_(
                    select(OrganizationMembership.organization_id).where(
                        OrganizationMembership.user_id == user_id
                    )
                )
            ),
            select(CollectionShare.collection_id).where(
                or_(
                    CollectionShare.target_user_id == user_id,
                    CollectionShare.target_group_id.in_(_user_group_ids(user_id)),
                )
            ),
        )
    )


def _org_route_join(user_id: int) -> ColumnElement[bool]:
    """Join ``organization_membership`` to the caller's membership of the collection's org.

    One row at most (``uq_org_membership``), so the join never duplicates a collection, and a
    collection of an organization the caller does not belong to joins nothing.
    """
    return and_(
        OrganizationMembership.organization_id == Collection.organization_id,
        OrganizationMembership.user_id == user_id,
    )


def _org_route_open(user_id: int) -> ColumnElement[bool]:
    """``_org_base_rank(user_id) > 0`` for a collection joined by :func:`_org_route_join`.

    An org admin, the creator, or an unrestricted collection. The same rule as the rank CASE, read from the joined membership row instead of two
    correlated subplans per collection row (``role IS NULL`` and ``role = 'org:admin'``).
    """
    return or_(
        OrganizationMembership.role == ORG_ADMIN_ROLE,
        Collection.user_id == user_id,
        Collection.visibility != CollectionVisibility.RESTRICTED.value,
    )


def collection_ranks(db: Session, user_id: int) -> list[tuple[int, int]]:
    """``(collection_id, rank)`` for every collection ``user_id`` holds a rank on (any tenant)."""
    rank = _rank(user_id)
    rows = db.execute(select(Collection.id, rank).where(_may_hold_rank_pred(user_id), rank > 0))
    return [(int(cid), int(r)) for cid, r in rows]


def collection_rank(db: Session, collection_id: int, user_id: int) -> int:
    """The caller's rank on one collection (0 when none or when it does not exist)."""
    value = db.execute(select(_rank(user_id)).where(Collection.id == collection_id)).scalar()
    return int(value or 0)


def collection_tenant(db: Session, collection_id: int) -> tuple[int | None] | None:
    """``(organization_id,)`` of a collection, or ``None`` when it does not exist."""
    row = db.execute(
        select(Collection.organization_id).where(Collection.id == collection_id)
    ).first()
    return (row[0],) if row else None


def collection_id_by_uuid(db: Session, collection_uuid: UUID) -> int | None:
    """The id of the collection with ``collection_uuid``, or ``None``."""
    value = db.execute(select(Collection.id).where(Collection.uuid == collection_uuid)).scalar()
    return int(value) if value is not None else None


def org_member_roles(db: Session, organization_id: int) -> list[tuple[int, str]]:
    """``(user_id, role)`` of every member of an organization."""
    rows = db.execute(
        select(OrganizationMembership.user_id, OrganizationMembership.role).where(
            OrganizationMembership.organization_id == organization_id
        )
    )
    return [(int(uid), str(role)) for uid, role in rows]


def collection_share_targets(
    db: Session, collection_id: int
) -> list[tuple[int | None, int | None]]:
    """``(target_user_id, target_group_id)`` of every share of a collection."""
    rows = db.execute(
        select(CollectionShare.target_user_id, CollectionShare.target_group_id).where(
            CollectionShare.collection_id == collection_id
        )
    )
    return [(u, g) for u, g in rows]


def group_member_user_ids(db: Session, group_ids: Sequence[int]) -> set[int]:
    """Ids of every member of the given groups."""
    stmt = select(UserGroupMember.user_id).where(UserGroupMember.group_id.in_(group_ids))
    return {int(uid) for uid in db.execute(stmt).scalars()}


# --- the organization-collection file route ---------------------------------------------


def org_collection_file_ids_stmt(user_id: int, organization_id: OrgScope) -> Select[Any]:
    """``SELECT media_file_id`` of files readable through an organization collection.

    A member of an organization collection they may see reads the organization's files in it
    (decision D-3 of the governance plan). ``organization_id`` is the usual default-deny tenant
    gate: an int keeps that org, ``None`` (personal) yields nothing, ``UNSCOPED`` spans every
    org the caller belongs to. Quarantine is the caller's concern, as for every file query.
    """
    stmt = (
        select(CollectionMember.media_file_id)
        .join(Collection, Collection.id == CollectionMember.collection_id)
        .join(OrganizationMembership, _org_route_join(user_id))
        .join(
            MediaFile,
            and_(
                MediaFile.id == CollectionMember.media_file_id,
                MediaFile.organization_id == Collection.organization_id,
            ),
        )
        .where(_org_route_open(user_id))
    )
    gate = org_scope_pred(Collection.organization_id, organization_id)
    return stmt.where(gate) if gate is not None else stmt


def file_readable_via_org_collection(db: Session, file_id: int, user_id: int) -> bool:
    """True when ``file_id`` sits in an organization collection ``user_id`` may see."""
    stmt = org_collection_file_ids_stmt(user_id, UNSCOPED).where(
        CollectionMember.media_file_id == file_id
    )
    return db.execute(select(stmt.exists())).scalar() is True


def org_readable_collection_ids(db: Session, user_id: int, organization_id: int) -> list[int]:
    """Ids of ``organization_id``'s collections ``user_id`` reads files through (membership route)."""
    rows = db.execute(
        select(Collection.id)
        .join(OrganizationMembership, _org_route_join(user_id))
        .where(Collection.organization_id == organization_id, _org_route_open(user_id))
    ).scalars()
    return [int(cid) for cid in rows]


# --- what a surface may name ----------------------------------------------------------------


def collection_ids_in_tenant(
    db: Session, collection_ids: Iterable[int], organization_id: OrgScope
) -> set[int]:
    """The subset of ``collection_ids`` in the tenant (``UNSCOPED``: all of them that exist)."""
    stmt = select(Collection.id).where(Collection.id.in_(list(collection_ids)))
    tenant_pred = org_scope_pred(Collection.organization_id, organization_id)
    if tenant_pred is not None:
        stmt = stmt.where(tenant_pred)
    return {int(cid) for cid in db.execute(stmt).scalars()}


def collections_by_ids_and_uuids(
    db: Session, collection_ids: Iterable[int], collection_uuids: Iterable[str | UUID]
) -> list[Collection]:
    """The collections among ``collection_ids`` whose uuid is named, by id."""
    stmt = select(Collection).where(
        Collection.id.in_(list(collection_ids)),
        Collection.uuid.in_([str(c) for c in collection_uuids]),
    )
    return list(db.execute(stmt.order_by(Collection.id)).scalars().all())


def usable_collections(
    db: Session,
    user_id: int,
    organization_id: int | None | ColumnElement[Any],
    min_rank: int,
    collection_uuids: Iterable[str | UUID] | None,
) -> list[Collection]:
    """The tenant's collections ``user_id`` holds at least ``min_rank`` on, by id (one statement).

    ``organization_id`` may be a scalar SQL expression (a file's own org column) so a batched
    caller keeps its statement count constant.
    """
    if isinstance(organization_id, int) or organization_id is None:
        tenant = collection_tenant_pred(user_id, organization_id)
    else:
        tenant = or_(
            and_(organization_id.is_(None), collection_tenant_pred(user_id, None)),
            Collection.organization_id == organization_id,
        )
    stmt = select(Collection).where(_rank(user_id) >= min_rank, tenant)
    if collection_uuids is not None:
        stmt = stmt.where(Collection.uuid.in_([str(c) for c in collection_uuids]))
    return list(db.execute(stmt.order_by(Collection.id)).scalars().all())


def file_tenants(db: Session, file_ids: Sequence[int]) -> list[tuple[int, int | None]]:
    """``(file_id, organization_id)`` of each existing file among ``file_ids``."""
    rows = db.execute(
        select(MediaFile.id, MediaFile.organization_id).where(MediaFile.id.in_(file_ids))
    )
    return [(int(fid), org) for fid, org in rows]


def tenant_collections_on_files(
    db: Session, file_ids: Sequence[int], user_id: int, organization_id: int | None
) -> list[tuple[int, Collection]]:
    """``(file_id, collection)`` per tenant collection of the caller holding one of the files.

    The caller's own collections in the tenant (``collection_tenant_pred``), by name then id.
    """
    rows = db.execute(
        select(CollectionMember.media_file_id, Collection)
        .join(Collection, Collection.id == CollectionMember.collection_id)
        .where(
            CollectionMember.media_file_id.in_(file_ids),
            collection_tenant_pred(user_id, organization_id),
        )
        .order_by(Collection.name, Collection.id)
    )
    return [(int(fid), collection) for fid, collection in rows]


def collection_member_file_uuids(db: Session, collection_id: int, limit: int) -> list[str]:
    """Uuids of at most ``limit`` files in a collection."""
    rows = db.execute(
        select(MediaFile.uuid)
        .join(CollectionMember, CollectionMember.media_file_id == MediaFile.id)
        .where(CollectionMember.collection_id == collection_id)
        .order_by(MediaFile.id)
        .limit(limit)
    ).scalars()
    return [str(u) for u in rows]
