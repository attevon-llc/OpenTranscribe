"""Keeping watch sources' stored tag names in step with the tags they refer to.

A watch source remembers the tags to apply to imported files as plain names. When a tag is
renamed, merged or deleted those names would silently start creating the old tag again, so
every tag operation rewrites them. Nothing here commits.
"""

from __future__ import annotations

from collections import defaultdict

from sqlalchemy.orm import Session

from app.models.watch_source import WatchSource
from app.services.tags.tag_service import normalize_tag_name
from app.services.tags.tag_service import stored_normalized_name
from app.services.tags.tag_stored_names_queries import sources_of
from app.services.tags.tag_stored_names_queries import tenant_tags_named

_Tenant = tuple[str | int, ...]


def _shadowed_by_tenant_tags(
    db: Session, sources: list[WatchSource], doomed: set[str]
) -> dict[_Tenant, set[str]]:
    """Which doomed names each source's own tenant already holds as its own tag.

    Used when a system tag goes away: a source whose tenant has its own tag of that name keeps
    using it, so its stored name must stay.
    """
    org_ids = {s.organization_id for s in sources if s.organization_id is not None}
    user_ids = {s.user_id for s in sources if s.organization_id is None}
    held: dict[_Tenant, set[str]] = defaultdict(set)
    for tag in tenant_tags_named(db, org_ids, user_ids, doomed):
        form = stored_normalized_name(tag)
        if form not in doomed:
            continue
        if tag.organization_id is not None:
            held[("org", int(tag.organization_id))].add(form)
        elif tag.user_id is not None:
            held[("user", int(tag.user_id))].add(form)
    return held


def _rewritten(entries: list, active: set[str], replacement: str | None) -> list:
    """The list with active names replaced (or dropped) and repeated names collapsed."""
    seen: set[str] = set()
    result: list = []
    for entry in entries:
        if isinstance(entry, str):
            form = normalize_tag_name(entry)
            if form in active:
                if replacement is None:
                    continue
                entry, form = replacement, normalize_tag_name(replacement)
            if form:
                if form in seen:
                    continue
                seen.add(form)
        result.append(entry)
    return result


def rewrite_stored_tag_names(
    db: Session, doomed_normalized: set[str], replacement: str | None, *, tenant: _Tenant
) -> int:
    """Replace (or drop) tag names that normalize to one of ``doomed_normalized``.

    A list that is walked also loses its repeated names, whether or not they were affected.

    Args:
        db: Session; changes are flushed, not committed.
        doomed_normalized: Normalized names of the tags going away.
        replacement: The surviving tag's name, or None to just remove the names.
        tenant: ``("org", id)``, ``("user", id)`` or ``("system",)``: whose sources to
            rewrite. A system tag reaches every source, except those whose own tenant holds a
            tag of that name.

    Returns:
        The number of watch sources changed.
    """
    if not doomed_normalized:
        return 0
    sources = sources_of(db, tenant)
    shadowed: dict[_Tenant, set[str]] = {}
    if tenant == ("system",) and sources:
        shadowed = _shadowed_by_tenant_tags(db, sources, doomed_normalized)

    changed = 0
    for source in sources:
        entries = source.tag_names
        if not isinstance(entries, list):
            continue
        own: _Tenant = (
            ("org", int(source.organization_id))
            if source.organization_id is not None
            else ("user", int(source.user_id))
        )
        active = doomed_normalized - shadowed.get(own, set())
        if not active:
            continue
        updated = _rewritten(entries, active, replacement)
        if updated != entries:
            source.tag_names = updated
            changed += 1
    if changed:
        db.flush()
    return changed
