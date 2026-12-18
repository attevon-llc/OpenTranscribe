"""The one rule for which collections a caller may see, and which files that makes readable.

Every surface that can name a collection, filter by one, or reach a file through one asks
here (issues #1051, #1275; ``docs/design/v060_org_content_governance_plan.md`` section 3.1):
the collection lists, the file page's collection list, search cards and the search filter,
chat scope, auto-label and topic suggestions, and the upload targets.

``PermissionService.get_collection_permission`` / ``get_accessible_collection_ids`` delegate
to :func:`collection_permission_ranks`, so there is exactly one statement that decides a
caller's permission on a collection. ``permission_queries.org_collection_file_ids_stmt`` is
the file-read route that statement gives: a member of a collection they may see can read the files in it
(the organization model of v422; before #1275 only the collection LIST honoured it).

Never join ``Collection`` to a file outside this module to show or filter by it: a raw join
names collections the caller cannot open. Every statement of the rule is in
``permission_queries`` (the repository layer), where its plan is tested.
"""

from collections.abc import Iterable
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement
from sqlalchemy.orm import Session

from app.core.enums import CollectionVisibility
from app.core.tenancy import UNSCOPED
from app.core.tenancy import OrgScope
from app.core.tenancy import _Unscoped
from app.models.collection import Collection
from app.services.access import permission_queries as q
from app.services.access.permission_queries import ORG_ADMIN_ROLE
from app.services.access.permission_service import PERMISSION_LEVELS
from app.services.access.permission_service import PERMISSION_NAMES

#: Search filter value for a collection the caller cannot see. No row has a negative id, so
#: the filter matches nothing: it neither widens to every file nor errors, which would let
#: the response tell an unseen collection's existence apart from an unknown one.
NO_VISIBLE_COLLECTION = -1


def collection_permission_ranks(db: Session, user_id: int) -> dict[int, str]:
    """Permission name by collection id, for every collection ``user_id`` may see (any tenant).

    The single statement behind ``PermissionService.get_collection_permission`` and
    ``get_accessible_collection_ids``. Callers apply their own tenant predicate.
    """
    return {cid: PERMISSION_NAMES[r] for cid, r in q.collection_ranks(db, user_id)}


def collection_permission(db: Session, collection_id: int, user_id: int) -> str | None:
    """The caller's permission on one collection (``viewer`` | ``editor`` | ``owner``), or None."""
    value = q.collection_rank(db, collection_id, user_id)
    return PERMISSION_NAMES[value] if value else None


def collection_is_hidden_from(db: Session, collection: Collection, user_id: int) -> bool:
    """True when ``collection`` is restricted and ``user_id`` holds no permission on it.

    The 404 rule for a collection addressed by uuid: an unrestricted collection is never
    "hidden" here (an out-of-tenant one is refused by the usual tenant gate), and a
    restricted one is hidden from everyone who is not its creator, an organization admin or
    a share target, including platform staff under a support-access grant.
    """
    if collection.visibility != CollectionVisibility.RESTRICTED.value:
        return False
    return collection_permission(db, collection.id, user_id) is None


def members_without_access(db: Session, collection: Collection) -> list[int]:
    """Ids of the collection's organization members who hold NO permission on it.

    Set-based (three reads however large the organization): members who are neither its
    creator, an organization admin, a direct share target nor in a share's group. For an
    unrestricted collection that is nobody, so it doubles as "who just lost sight of it"
    when a collection is restricted. Empty for a personal collection.
    """
    if (
        collection.organization_id is None
        or collection.visibility != CollectionVisibility.RESTRICTED.value
    ):
        return []
    rows = q.org_member_roles(db, collection.organization_id)
    shares = q.collection_share_targets(db, collection.id)
    named = {int(u) for u, _g in shares if u is not None}
    group_ids = [int(g) for _u, g in shares if g is not None]
    if group_ids:
        named |= q.group_member_user_ids(db, group_ids)
    return [
        int(uid)
        for uid, role in rows
        if role != ORG_ADMIN_ROLE and uid != collection.user_id and int(uid) not in named
    ]


def org_readable_collection_ids(db: Session, user_id: int, organization_id: int) -> list[int]:
    """Ids of ``organization_id``'s collections ``user_id`` reads files through (membership route).

    The search index arm: a chunk whose ``collection_ids`` names one of these is readable by the
    caller even when ``accessible_user_ids`` does not list them.
    """
    return q.org_readable_collection_ids(db, user_id, organization_id)


def visible_collection_ids(db: Session, user_id: int, organization_id: OrgScope) -> set[int]:
    """Ids of the collections ``user_id`` may see in the tenant ``organization_id``.

    Visible means owned, a collection of one of the caller's organizations, or shared with
    the caller or one of their groups (:func:`collection_permission_ranks`).
    ``organization_id`` is the default-deny tenant gate of ``org_scope_pred``: an int keeps
    that organization's collections, ``None`` keeps personal ones, ``UNSCOPED`` applies none.
    """
    accessible = collection_permission_ranks(db, user_id)
    if not accessible:
        return set()
    return q.collection_ids_in_tenant(db, accessible, organization_id)


def visible_collections_by_uuid(
    db: Session, user_id: int, organization_id: OrgScope, collection_uuids: Iterable[str | UUID]
) -> list[Collection]:
    """The named collections the caller may see in the tenant; anything else is absent."""
    visible = visible_collection_ids(db, user_id, organization_id)
    if not visible:
        return []
    return q.collections_by_ids_and_uuids(db, visible, collection_uuids)


def usable_collections(
    db: Session,
    user_id: int,
    organization_id: int | None | ColumnElement[Any],
    *,
    min_permission: str = "editor",
    collection_uuids: Iterable[str | UUID] | None = None,
) -> list[Collection]:
    """The tenant's collections ``user_id`` holds at least ``min_permission`` on, by id.

    The one lookup for "put a file into a collection" and "match a suggested name against
    the collections this person can actually use": the tenant gate
    (``PermissionService.collection_tenant_pred``: an org's collections, or the caller's own
    personal ones) intersected with the caller's permission, in ONE statement. A collection
    the caller cannot see is simply absent, so a caller cannot tell it from one that does
    not exist. ``collection_uuids`` narrows to those collections. ``organization_id`` may be
    a scalar SQL expression (a file's own org column) so a batched caller keeps its
    statement count constant.
    """
    return q.usable_collections(
        db, user_id, organization_id, PERMISSION_LEVELS[min_permission], collection_uuids
    )


def collections_on_files(
    db: Session,
    file_ids: Iterable[int],
    user_id: int,
    organization_id: OrgScope = UNSCOPED,
) -> dict[int, list[Collection]]:
    """The collections each file belongs to that the caller may see named on it, by file id.

    The membership rule is the file page's: the caller's own collections in the file's tenant
    (their personal collections for a personal file, the organization's collections for an
    organization file, v422), restricted to :func:`visible_collection_ids`. Batched for a
    whole result page: a constant number of queries however many files are passed (one more
    per distinct tenant when ``organization_id`` is ``UNSCOPED``). Collections are sorted by
    name; a file in no visible collection is absent from the result.
    """
    wanted = sorted({int(file_id) for file_id in file_ids})
    if not wanted:
        return {}

    files_by_tenant: dict[int | None, list[int]]
    if isinstance(organization_id, _Unscoped):
        files_by_tenant = {}
        for file_id, file_org in q.file_tenants(db, wanted):
            files_by_tenant.setdefault(file_org, []).append(file_id)
    else:
        files_by_tenant = {organization_id: wanted}

    visible = visible_collection_ids(db, user_id, organization_id)
    if not visible:
        return {}

    result: dict[int, list[Collection]] = {}
    for tenant, tenant_file_ids in files_by_tenant.items():
        for file_id, collection in q.tenant_collections_on_files(
            db, tenant_file_ids, user_id, tenant
        ):
            if collection.id in visible:
                result.setdefault(file_id, []).append(collection)
    return result


def collection_member_file_uuids(db: Session, collection_id: int, limit: int) -> list[str] | None:
    """Uuids of the files in a collection, from Postgres, or ``None`` above ``limit``.

    The search collection filter matches on these rather than on the chunk documents'
    denormalized ``collection_ids``: that field is written only when a file is (re)indexed,
    so a file added to a collection afterwards (an AI auto-collection, a user's "add to
    collection") never matched its own collection's filter. ``collection_id`` is the
    already-resolved id from :func:`resolve_collection_filter`; the caller's access is
    enforced by the search's own ``accessible_user_ids`` term.
    """
    uuids = q.collection_member_file_uuids(db, collection_id, limit + 1)
    if len(uuids) > limit:
        return None
    return uuids


def resolve_collection_filter(
    db: Session,
    *,
    user_id: int,
    organization_id: OrgScope,
    collection_uuid: UUID | None = None,
    collection_id: int | None = None,
) -> int | None:
    """The collection id a search may filter by, or ``None`` when no filter was asked for.

    A collection the caller cannot see (or that does not exist) resolves to
    :data:`NO_VISIBLE_COLLECTION`, so the filter returns an empty page with 200 rather than
    a different answer for "exists but hidden" and "unknown".
    """
    if collection_uuid is None and collection_id is None:
        return None
    if collection_uuid is not None:
        resolved = q.collection_id_by_uuid(db, collection_uuid)
    else:
        resolved = collection_id
    if resolved is None or resolved not in visible_collection_ids(db, user_id, organization_id):
        return NO_VISIBLE_COLLECTION
    return int(resolved)
