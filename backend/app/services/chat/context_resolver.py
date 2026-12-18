"""Resolve a chat scope (files / collections / tags) to concrete file UUIDs.

Scope resolution happens in **Postgres, not OpenSearch**. The index carries
denormalized ``collection_ids`` / ``tags`` / ``accessible_user_ids`` fields, but
those can lag a share change or a quarantine flag by a reindex; sharing and
takedown semantics are authoritative in the relational tables. Resolving here and
passing an explicit uuid list to the retriever means an unshared or quarantined
file cannot leak into a prompt through a stale document — **for a turn that
resolves to an explicit list.**

⚠️ That guarantee does NOT cover the unscoped case. ``resolve_scope_file_uuids``
returns ``None`` when ``scope.is_empty`` (see its docstring), which skips every
function in this module entirely — an empty scope was never a wide "no
predicate" pass through here, it is a request that never reaches it. Quarantine
is not an OpenSearch filter field, so an unscoped turn used to retrieve a
quarantined file's chunks and digest sections unfiltered; that gap is closed in
``evidence.py``'s ``_drop_quarantined_hits`` (phase 3.5 of ``_prepare_context``),
not in this module. Sharing is not similarly exposed on the unscoped path — the
index's ``accessible_user_ids`` term (``hybrid_search_service._build_filters``)
enforces it there — only quarantine, which the index carries no field for at
all, needed a second gate.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.orm import Session

from app.auth.service_accounts import is_service_account
from app.core import chat_defaults
from app.core.exceptions import ConflictError
from app.core.exceptions import DomainError
from app.core.exceptions import InvalidInputError
from app.schemas.chat import ChatScope
from app.services.access.request_context import RequestContext
from app.services.chat import scope_queries
from app.services.chat.conversation_queries import reachable_file_count
from app.services.files.hidden_media_service import hidden_uuids

logger = logging.getLogger(__name__)


#: ``detail.code`` of the 409 a turn gets when its whole scope was destroyed (issue #1213).
SCOPE_UNAVAILABLE_CODE = "chat_scope_unavailable"


class ChatScopeUnavailableError(ConflictError):
    """No recording the scope names is reachable any more, and nothing else keeps it alive (409).

    Destroyed and no longer shared read the same here (:func:`scope_is_unavailable`), so the
    message says "not available", never "deleted".

    Raised instead of answering from an empty scope: the scope keeps its dead UUIDs on purpose
    (removing them would widen it to "everything"), so the user has to re-choose.
    """

    def __init__(self) -> None:
        """Initialize the ChatScopeUnavailableError."""
        super().__init__(
            {
                "code": SCOPE_UNAVAILABLE_CODE,
                "message": (
                    "None of the recordings this conversation searches is available any more."
                ),
            }
        )


def _only_explicit_files(scope: ChatScope) -> bool:
    """The scope names recordings by uuid and nothing that could still gain files."""
    return bool(scope.file_uuids) and not scope.collection_uuids and not scope.tag_names


def scope_is_unavailable(db: Session, ctx: RequestContext, scope: ChatScope) -> bool:
    """Whether every recording ``scope`` names explicitly is gone for this caller.

    Gone means no row the caller owns or is shared in this tenant: one that is merely
    unfinished, trashed or quarantined keeps today's fail-closed empty scope. A row the caller
    has no relation to reads exactly like a destroyed one, so the answer never confirms that
    someone else's recording exists (GH #514). Speakers narrow within recordings and do not
    keep a scope alive.
    """
    return _only_explicit_files(scope) and available_scope_file_count(db, ctx, scope) == 0


def available_scope_file_count(db: Session, ctx: RequestContext, scope: ChatScope) -> int:
    """How many of the recordings ``scope`` picks explicitly the caller can still reach.

    The same rule :func:`scope_is_unavailable` applies, as a number: the chat context bar shows
    it, so a deleted pick stops counting as a source (#1213). Unreachable and nonexistent
    picks count alike, so the number confirms nothing about another user's recordings.
    """
    return reachable_file_count(
        db, scope.file_uuids, user_id=ctx.user.id, organization_id=ctx.org_id
    )


def _resolve_explicit_files(db: Session, ctx: RequestContext, file_uuids: list[str]) -> set[str]:
    """The explicitly selected files the caller may read; inaccessible ones are skipped.

    One statement for every pick (``scope_queries.explicit_file_uuids``): it was one
    ``get_file_by_uuid_with_permission`` call, several statements, per pick. The rule is that
    function's without a platform bypass, and that is deliberate: the admin bypass exists for
    the *review* surfaces (file detail/stream/download) and has no counterpart in the chat
    retrieval plane, where ``hybrid_search_service._build_filters`` gates every OpenSearch read
    on ``accessible_user_ids`` with no admin arm. A file an admin neither owns nor was shared
    would resolve here and then retrieve nothing: a silent empty answer, two access rules for
    the same file that disagree. Admins keep the review UI for quarantined content; chat is a
    retrieval surface, not a review one.
    """
    resolved = scope_queries.explicit_file_uuids(
        db,
        file_uuids,
        user_id=ctx.user.id,
        organization_id=ctx.org_id,
        owned_only=is_service_account(ctx.user),
    )
    skipped = len(set(file_uuids)) - len(resolved)
    if skipped:
        logger.info("Chat scope: skipped %d inaccessible or unfinished file(s)", skipped)
    return resolved


def _resolve_collections(db: Session, ctx: RequestContext, collection_uuids: list[str]) -> set[str]:
    """Expand collections the caller owns or has shared access to.

    No admin bypass, on purpose (same reasoning as ``_resolve_explicit_files``):
    an admin-only bypass here used to let a requested collection resolve
    without the caller actually having a share of it, but retrieval's
    read-access OpenSearch filter has no admin arm to match — the
    files would resolve into scope and then retrieve zero excerpts, an
    unexplained empty answer rather than the intended "admin can see
    everything". Resolving as an ordinary user keeps this axis honest about
    what the turn can actually retrieve.
    """
    if not collection_uuids:
        return set()

    from app.services.media_collections.collection_visibility import visible_collections_by_uuid

    # The caller's visible collections of THIS tenant (owned, their org's, shared in): a
    # restricted collection they cannot see is simply not among them.
    allowed_ids = [
        c.id for c in visible_collections_by_uuid(db, ctx.user.id, ctx.org_id, collection_uuids)
    ]
    if not allowed_ids:
        return set()

    return scope_queries.collection_file_uuids(db, allowed_ids, organization_id=ctx.org_id)


def _resolve_tags(db: Session, ctx: RequestContext, tag_names: list[str]) -> set[str]:
    """Expand tags to every file the caller can READ that carries them.

    Routed through the accessible-files subquery — the same sharing rule
    ``endpoints/tags.py:_visible_to`` and every owner-scoped listing use, which
    already covers owned files plus collections shared directly and via groups,
    and applies the tenant gate. This axis used to filter on
    ``MediaFile.user_id == ctx.user.id`` while ``_resolve_collections`` honoured
    sharing, so scoping a chat by a tag spanning shared recordings silently
    dropped them and the model answered from the remainder with no signal that
    anything had been excluded (issue #385).

    Tag names are unique **per owner**, so matching by name deliberately spans
    every user's tag row: the sharee's "atlas" scope must reach the owner's
    atlas-tagged recording they were given access to.

    No admin bypass — same as every other axis in this module (``_resolve_
    collections`` included; it lost its own admin bypass in the same pass this
    one did, so the "unlike collections" phrasing this docstring used to carry
    was already stale). A collection or an explicit file is named by uuid; a
    tag name is a wide net, and giving admins a tenant-wide one here would
    resolve tags their own tag picker (``_visible_to``) never shows them.
    Admins do NOT keep quarantine visibility here either: ``scope_queries._visible_files``
    excludes a quarantined file for every caller, admin included.
    """
    if not tag_names:
        return set()

    # A tag is a wide net, not a pick: the caller's hidden files stay out of it (issue
    # #1102), exactly as they stay out of the tag's file list. A file picked by uuid is kept.
    return scope_queries.tag_file_uuids(
        db, tag_names, user_id=ctx.user.id, organization_id=ctx.org_id
    )


def resolve_scope_file_uuids(
    db: Session,
    ctx: RequestContext,
    scope: ChatScope,
    *,
    diagnostics: dict[str, Any] | None = None,
) -> list[str] | None:
    """Resolve a chat scope to the file UUIDs retrieval may search.

    Args:
        db: Database session.
        ctx: Request context (user + tenant scope).
        scope: The conversation's pinned or per-request scope.
        diagnostics: Optional out-param (same shape as
            ``search.chunk_retrieval.retrieve_chunks``'s ``diagnostics``
            param). When given, ``diagnostics["files_dropped"]`` is set to how
            many of ``scope.file_uuids`` — the EXPLICIT picks, the axis a file
            picker UI offers — could not be resolved (inaccessible, deleted,
            or quarantined), never set at all when none were. Without this an
            admin who picks 40 recordings the scope then resolves to 3 gets an
            answer that covers 3 while `files_searched` reports nothing was
            excluded — `_resolve_explicit_files` only logs the skip
            (``logger.info``), which is invisible outside a log tail.

    Returns:
        ``None`` when the scope is empty — meaning "every transcript the caller
        can access" (minus the caller's hidden files, dropped at phase 3.5 by
        ``context_prep._drop_quarantined``), enforced downstream by the
        ``accessible_user_ids`` term rather than by an enumerated list. Otherwise the union of the resolved
        files (possibly empty, which correctly matches nothing).

    Raises:
        InvalidInputError: 400 when the scope resolves to more files than
            :data:`app.core.chat_defaults.CHAT_MAX_SCOPE_FILES`.
        ChatScopeUnavailableError: 409 when every explicit pick was destroyed and the scope
            has no collection or tag (:func:`scope_is_unavailable`).
    """
    if scope.is_empty:
        return None

    explicit_resolved = _resolve_explicit_files(db, ctx, scope.file_uuids)
    if diagnostics is not None and scope.file_uuids:
        dropped = len(set(scope.file_uuids)) - len(explicit_resolved)
        if dropped > 0:
            diagnostics["files_dropped"] = dropped

    if not explicit_resolved and scope_is_unavailable(db, ctx, scope):
        raise ChatScopeUnavailableError()

    resolved = set(explicit_resolved)
    resolved |= _resolve_collections(db, ctx, scope.collection_uuids)
    resolved |= _resolve_tags(db, ctx, scope.tag_names)

    if len(resolved) > chat_defaults.CHAT_MAX_SCOPE_FILES:
        raise InvalidInputError(
            f"Selection resolves to {len(resolved)} files; "
            f"the maximum is {chat_defaults.CHAT_MAX_SCOPE_FILES}. Narrow the selection."
        )

    logger.info(
        "Chat scope resolved: %d files (from %d files, %d collections, %d tags)",
        len(resolved),
        len(scope.file_uuids),
        len(scope.collection_uuids),
        len(scope.tag_names),
    )
    return sorted(resolved)


def unscoped_hidden_file_uuids(
    db: Session, ctx: RequestContext, file_uuids: list[str] | None
) -> frozenset[str]:
    """The caller's hidden files to leave out of THIS turn's evidence (issue #1102).

    Only an unscoped turn (``file_uuids is None``, "All transcripts") leaves them out: a
    chosen scope keeps every file in it, because hide is a view preference and not access
    control. Resolved here, in the route's session, so the turn's phases open none for it;
    ``context_prep._prepare_context`` hands it to retrieval, which leaves the files out of the query.
    """
    if file_uuids is not None:
        return frozenset()
    return frozenset(hidden_uuids(db, ctx.user.id))


def count_scope_files(db: Session, ctx: RequestContext, scope: ChatScope) -> int:
    """File count for a scope, for the context-size estimator.

    An empty scope counts every accessible completed transcript, which is what
    "All transcripts" would actually search.
    """
    if scope.is_empty:
        # "All transcripts" — count every file retrieval would actually search:
        # owned AND shared, through the same accessible-files subquery
        # `_resolve_tags` uses. This used to count owned files only, so a
        # caller whose library is entirely shared-with-them saw the estimator
        # report "0 recordings, ~0% of context" for a scope that in fact
        # searches everything they can read (the OVER-restriction half of this
        # fix; the LEAK half would be reporting files the caller cannot read,
        # which this cannot do — it is the identical rule retrieval's
        # `accessible_user_ids` term enforces, not a wider one).
        # Hidden files are left out of "All transcripts" (issue #1102), so count them out.
        return scope_queries.accessible_file_count(
            db, user_id=ctx.user.id, organization_id=ctx.org_id
        )

    # Count without enforcing the 500-file ceiling: the estimator exists to WARN
    # about oversized selections, so raising there would silence it exactly when
    # it is most useful.
    try:
        resolved = resolve_scope_file_uuids(db, ctx, scope)
    except ChatScopeUnavailableError:
        return 0
    except DomainError as exc:
        if exc.status_code != 400:
            raise
        return chat_defaults.CHAT_MAX_SCOPE_FILES + 1
    return len(resolved) if resolved is not None else 0
