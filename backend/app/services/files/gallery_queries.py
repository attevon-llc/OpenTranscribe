"""The gallery's own statements: its facets, its owner list and the subqueries its filters use.

``file_list_filters`` composes a gallery or collection-media query from predicates; the
statements it needs live here, in the repository layer, so each is plan-tested over the library
world (``tests/unit/files/test_gallery_query_plans.py``). The visibility predicate itself is
``PermissionService.get_accessible_file_ids_subquery``; nothing here is a second copy of it.
"""

from __future__ import annotations

from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import Exists
from sqlalchemy import Float
from sqlalchemy import Integer
from sqlalchemy import Select
from sqlalchemy import String
from sqlalchemy import cast
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.tenancy import UNSCOPED
from app.core.tenancy import OrgScope
from app.core.tenancy import _Unscoped
from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.tag import FileTag
from app.models.tag import Tag
from app.models.user import User
from app.services.access.platform_bypass import PlatformBypass
from app.services.files.file_availability import available_pred
from app.services.files.file_availability import unavailable_list_exempt
from app.services.files.file_owner_queries import distinct_owner_ids
from app.services.files.hidden_media_service import hidden_mode_pred
from app.services.holds.hold_guard import held_count_in

# Query-cost bound on the owner-facet endpoint (issue #966). NOT a security
# control — the security boundary is the join predicate in
# `get_accessible_owners` (the same `get_accessible_file_ids_subquery`/org-scope
# predicate `GET /files` itself uses). Raising this number only changes how many
# rows a single request can cost; it does not widen who can be seen.
OWNER_FACET_LIMIT = 100


def resolve_owner_user_ids(db: Session, owner: list[UUID] | None) -> list[int] | None:
    """Translate the ``owner`` query param's UUIDs into internal user ids.

    No authorization check happens here — the caller applies the resulting ids
    as a predicate *inside* an already-authorized file set (the
    ``get_accessible_file_ids_subquery`` union for a normal user, or the
    tenant-org predicate for an admin — see ``list_media_files`` and
    ``get_accessible_owners``), so a UUID that does not name an owner the
    caller can actually see just matches zero rows; it cannot widen the set.

    Args:
        db: Database session.
        owner: Requested owner UUIDs, or ``None``/empty for "no owner filter".

    Returns:
        ``None`` when no filter was requested. Otherwise a list of internal
        user ids — ``[-1]`` (an impossible id) when none of the requested
        UUIDs resolved to a real user, so an unmatched owner narrows to zero
        results rather than silently falling through to "unfiltered"
        (mirrors the ``file_type`` fix for issue #871).
    """
    if not owner:
        return None
    ids = [row[0] for row in db.query(User.id).filter(User.uuid.in_(owner)).all()]
    return ids or [-1]


def get_accessible_owners(
    db: Session,
    user_id: int,
    *,
    organization_id: OrgScope = UNSCOPED,
    bypass: PlatformBypass = PlatformBypass.none(),
) -> list[User]:
    """Distinct owners of the files THIS caller can already see (issue #966).

    SECURITY (constraint 1 of the #966 review): joins ``User`` against the
    IDENTICAL file-visibility predicate ``GET /files`` itself uses —
    ``PermissionService.get_accessible_file_ids_subquery`` for a normal
    caller (owned files + files reachable via a shared collection, grant or
    group), or the same tenant-org predicate ``list_media_files``'s own
    admin branch uses for an admin. This answers "whose files can *this*
    caller already see", never "who exists" — it deliberately does NOT reuse
    ``GET /users/search``'s tenant-wide directory scope, which would let any
    authenticated user enumerate every account in the organization.

    This is a CLOSED ENUMERATION endpoint: there is no free-text parameter
    here on purpose (constraint 2) — the caller receives the full (capped)
    list of owners they can already see and filters it client-side, the same
    shape ``SearchableMultiSelect`` already uses for tags/collections/speakers.
    A free-text parameter would turn an authorized list into an
    account-probing oracle.

    Args:
        db: Database session.
        user_id: The caller's internal id.
        organization_id: Active org id, ``None`` for personal, or ``UNSCOPED``
            (legacy) — tenant-gates the query exactly like ``list_media_files``.
        bypass: When it ``sees_all_in_scope``, mirrors ``list_media_files``'s admin
            branch (every file in the active org scope, not just the caller's
            accessible subset). The tenant predicate still applies.

    Returns:
        Up to :data:`OWNER_FACET_LIMIT` distinct ``User`` rows (constraint 4 —
        a QUERY COST bound only; see that constant's docstring for why it must
        never be mistaken for the security boundary, which is the join
        predicate above).
    """
    if bypass.sees_all_in_scope:
        if not isinstance(organization_id, _Unscoped):
            org_pred = (
                MediaFile.organization_id == organization_id
                if organization_id is not None
                else MediaFile.organization_id.is_(None)
            )
            file_pred: sa.ColumnElement[bool] = org_pred
        else:
            file_pred = sa.true()
    else:
        from app.services.access.permission_service import PermissionService

        accessible_sq = PermissionService.get_accessible_file_ids_subquery(
            db, user_id, organization_id=organization_id
        )
        file_pred = MediaFile.id.in_(select(accessible_sq))

    # The distinct owner ids first, then the users: joining every accessible file to ``user``
    # and de-duplicating the joined rows sorted all of them (#1337 G11).
    owner_ids = distinct_owner_ids(
        sa.and_(file_pred, available_pred(include_quarantined=unavailable_list_exempt(bypass)))
    )
    return (
        db.query(User)
        .filter(User.id.in_(owner_ids))
        .order_by(User.full_name, User.email, User.id)
        .limit(OWNER_FACET_LIMIT)
        .all()
    )


def get_metadata_filters(
    db: Session,
    user_id: int,
    ownership: str = "all",
    *,
    organization_id: OrgScope = UNSCOPED,
    include_quarantined: bool = False,
    owner_user_ids: list[int] | None = None,
    hidden: str = "exclude",
) -> dict:
    """Get available metadata filters for the user's accessible files.

    Consolidated into 2 queries (was 6) — one for distinct values, one for
    all min/max ranges — so PostgreSQL scans the table at most twice.

    Args:
        db: Database session
        user_id: User ID
        ownership: 'mine', 'shared', or 'all' (default: 'all')
        organization_id: Active org id, None for personal, or UNSCOPED (legacy) —
            tenant-gates every ownership branch (default-deny across scopes).
        include_quarantined: When False (default), quarantined (DMCA/legal-hold) files are
            excluded — matching every other read surface (A2). Facet VALUES
            (formats, codecs, languages, date/size ranges) drawn only from a
            quarantined file must not leak even though the file itself 404s.
        owner_user_ids: Optional owner-filter ids (issue #966), applied INSIDE
            the ownership-scoped predicate below via ``resolve_owner_user_ids``
            — so the facet counts this returns match what ``GET /files``
            itself would return for the same ``owner`` selection.
        hidden: The caller's hide rows (issue #1102), ``exclude`` (default) / ``include`` /
            ``only``, the same mode ``GET /files`` takes.

    Returns:
        Dictionary of available filter options
    """
    from sqlalchemy import and_

    from app.services.access.permission_service import PermissionService

    # Build the file filter based on ownership (tenant-gated)
    if ownership == "mine":
        file_filter = MediaFile.user_id == user_id
        if not isinstance(organization_id, _Unscoped):
            org_pred = (
                MediaFile.organization_id == organization_id
                if organization_id is not None
                else MediaFile.organization_id.is_(None)
            )
            file_filter = and_(file_filter, org_pred)
    elif ownership == "shared":
        accessible_sq = PermissionService.get_accessible_file_ids_subquery(
            db, user_id, organization_id=organization_id
        )
        file_filter = and_(MediaFile.id.in_(select(accessible_sq)), MediaFile.user_id != user_id)
    else:  # "all"
        accessible_sq = PermissionService.get_accessible_file_ids_subquery(
            db, user_id, organization_id=organization_id
        )
        file_filter = MediaFile.id.in_(select(accessible_sq))

    # A bare predicate, combined into two different queries below.
    file_filter = and_(file_filter, available_pred(include_quarantined=include_quarantined))
    # The caller's own hide rows (issue #1102), so the facets describe the list they filter.
    hidden_pred = hidden_mode_pred(user_id, hidden)
    if hidden_pred is not None:
        file_filter = and_(file_filter, hidden_pred)

    if owner_user_ids is not None:
        file_filter = and_(file_filter, MediaFile.user_id.in_(owner_user_ids))

    format_text = cast(MediaFile.metadata_important["format"], String)
    codec_text = cast(MediaFile.metadata_important["codec"], String)
    width_text = cast(MediaFile.metadata_important["width"], String)
    height_text = cast(MediaFile.metadata_important["height"], String)

    # --- Query 1: Distinct values (formats, codecs, languages) via array_agg ---
    #
    # `languages` rides this existing query rather than taking its own round trip
    # (#453). Transcription has always been multilingual — WhisperX detects 100+
    # languages and `MediaFile.language` records the code — but nothing ever offered
    # it as a filter, so a user with a mixed-language library had no way to narrow to
    # one. The chunk index has carried `language` as a filterable keyword all along.
    distinct_row = (
        db.query(
            func.array_agg(func.distinct(format_text)).filter(
                format_text.isnot(None), format_text != "null"
            ),
            func.array_agg(func.distinct(codec_text)).filter(
                codec_text.isnot(None), codec_text != "null"
            ),
            func.array_agg(func.distinct(MediaFile.language)).filter(
                MediaFile.language.isnot(None), MediaFile.language != ""
            ),
        )
        .filter(file_filter)
        .first()
    )

    formats = [v for v in (distinct_row[0] or []) if v] if distinct_row else []
    codecs = [v for v in (distinct_row[1] or []) if v] if distinct_row else []
    # Sorted so the filter list is stable between requests; array_agg order is not.
    languages = sorted(v for v in (distinct_row[2] or []) if v) if distinct_row else []

    # --- Query 2: All min/max ranges in a single table scan ---
    ranges = (
        db.query(
            func.min(cast(MediaFile.duration, Float)),
            func.max(cast(MediaFile.duration, Float)),
            func.min(cast(width_text, Integer)),
            func.max(cast(width_text, Integer)),
            func.min(cast(height_text, Integer)),
            func.max(cast(height_text, Integer)),
            func.min(MediaFile.file_size),
            func.max(MediaFile.file_size),
            # The computed "Legal hold" tag's count over the same scoped set. An uncorrelated
            # semi-join, not an EXISTS inside the aggregate (a per-row SubPlan, #1337 G8).
            held_count_in(file_filter),
        )
        .filter(file_filter)
        .first()
    )

    if ranges is not None:
        min_duration = float(ranges[0]) if ranges[0] is not None else 0.0
        max_duration = float(ranges[1]) if ranges[1] is not None else 0.0
        min_width = ranges[2] if ranges[2] is not None else 0
        max_width = ranges[3] if ranges[3] is not None else 0
        min_height = ranges[4] if ranges[4] is not None else 0
        max_height = ranges[5] if ranges[5] is not None else 0
        min_file_size = ranges[6] if ranges[6] is not None else 0
        max_file_size = ranges[7] if ranges[7] is not None else 0
        held_count = int(ranges[8] or 0)
    else:
        min_duration = max_duration = 0.0
        min_width = max_width = min_height = max_height = 0
        min_file_size = max_file_size = 0
        held_count = 0

    return {
        "formats": formats,
        "codecs": codecs,
        "languages": languages,
        "duration": {"min": min_duration, "max": max_duration},
        "file_size": {"min": min_file_size, "max": max_file_size},
        "resolution": {
            "width": {"min": min_width, "max": max_width},
            "height": {"min": min_height, "max": max_height},
        },
        "held_count": held_count,
    }


def files_with_all_tags(tags: list[str]) -> Select[tuple[int | None]]:
    """``SELECT media_file_id`` of the files carrying every tag name in ``tags`` (AND logic).

    One subquery with ``HAVING count(DISTINCT name)`` rather than one join per tag, which
    multiplied rows when several tags were selected. Counted over ``Tag.name``, not ``Tag.id``:
    since v374 the same name can exist as several rows (one per owner), and a file carrying two
    of them would otherwise satisfy a two-tag filter with a single distinct name.
    """
    return (
        select(FileTag.media_file_id)
        .join(Tag, Tag.id == FileTag.tag_id)
        .where(Tag.name.in_(tags))
        .group_by(FileTag.media_file_id)
        .having(func.count(func.distinct(Tag.name)) == len(tags))
    )


def speaker_matches(name_match: sa.ColumnElement[bool]) -> Exists:
    """``EXISTS`` a speaker of the outer ``media_file`` row satisfying ``name_match``.

    An EXISTS, not a join through the segments with DISTINCT: the planner stops at the first
    matching speaker of each file.
    """
    return (
        select(sa.literal(1))
        .select_from(Speaker)
        .where(Speaker.media_file_id == MediaFile.id, name_match)
        .exists()
    )
