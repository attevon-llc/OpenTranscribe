"""Turn a parsed query's operators into the search endpoint's filters (#1076 SQ-Q).

The parser (``query_syntax``) is pure; this is the part that needs the caller's session: a
``collection:<name>`` operator resolves through the same visibility rule as ``collection_uuid``
(a hidden, unknown or ambiguous name matches nothing). An explicit request parameter always wins
over the same filter written in the query, and the dropped operator is reported back so the
response can say so (``filters_applied["syntax_ignored"]``).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.collection import Collection
from app.services.collection_visibility import NO_VISIBLE_COLLECTION
from app.services.collection_visibility import resolve_collection_filter
from app.services.collection_visibility import visible_collection_ids
from app.services.search.query_syntax import ParsedQuery
from app.services.search.query_syntax import SyntaxQuery
from app.services.search.query_syntax import parse_query


def _collection_id_by_name(db: Session, *, user_id: int, organization_id: Any, name: str) -> int:
    """The id of the one visible collection called ``name`` (case-insensitive), else nothing."""
    visible = visible_collection_ids(db, user_id, organization_id)
    if not visible:
        return NO_VISIBLE_COLLECTION
    ids = [
        row[0]
        for row in db.query(Collection.id)
        .filter(Collection.id.in_(visible), func.lower(Collection.name) == name.lower())
        .limit(2)
        .all()
    ]
    if len(ids) != 1:
        return NO_VISIBLE_COLLECTION
    return (
        resolve_collection_filter(
            db, user_id=user_id, organization_id=organization_id, collection_id=ids[0]
        )
        or NO_VISIBLE_COLLECTION
    )


def apply_query_syntax(
    db: Session,
    *,
    user_id: int,
    organization_id: Any,
    q: str,
    filter_kwargs: dict[str, Any],
) -> tuple[str, dict[str, Any], list[str]]:
    """Parse ``q`` and merge its operators into ``filter_kwargs``.

    Returns:
        ``(search_text, merged_filter_kwargs, ignored_operators)``. ``search_text`` is a
        :class:`SyntaxQuery` when the query uses phrases, exclusions or OR, else the plain
        string the endpoint always sent.

    Raises:
        QuerySyntaxError: An operator value is invalid (the endpoint answers 400).
    """
    parsed: ParsedQuery = parse_query(q)
    merged = dict(filter_kwargs)
    ignored: list[str] = []
    wanted = parsed.filters

    def take(operator: str, key: str, value: Any) -> None:
        if not value:
            return
        if merged.get(key):
            ignored.append(operator)
            return
        merged[key] = value

    take("speaker", "speakers", list(wanted.speakers))
    take("tag", "tags", list(wanted.tags))
    take("type", "file_type", list(wanted.file_types))
    take("lang", "language", wanted.language)
    take("date", "date_from", wanted.date_from)
    take("date", "date_to", wanted.date_to)
    if wanted.collection is not None:
        if merged.get("collection_id") is not None:
            ignored.append("collection")
        else:
            merged["collection_id"] = _collection_id_by_name(
                db, user_id=user_id, organization_id=organization_id, name=wanted.collection
            )
    text: str = SyntaxQuery(parsed) if parsed.has_syntax or parsed.single_phrase else parsed.text
    return text, merged, list(dict.fromkeys(ignored))
