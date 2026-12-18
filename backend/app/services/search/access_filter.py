"""The OpenSearch read-access clause: who may read a chunk.

A chunk is readable by a caller when it lists them in ``accessible_user_ids`` (owner, explicit
shares; rewritten by ``update_file_access_index``) **or**, inside an organization, when its
``collection_ids`` names an organization collection the caller is a member of and may see
(issue #1275, governance plan D-3). The second arm is computed per request in Postgres from the
caller's current visibility, so joining or leaving an organization, or switching a collection
to restricted, takes effect on the next query with no reindex.

Every transcript-plane reader builds its ACL term through :func:`access_filter_clause`; a bare
``{"terms": {"accessible_user_ids": [...]}}`` beside it would silently hide files the rest of the
app lets the caller open.

The clause also drops trashed and quarantined files (issues #1101, #1253): their documents carry
``availability: trashed`` / ``quarantined`` (``availability_field``), and because every reader
already ANDs this clause in, the one edit here removes them from search hits, counts, facets,
suggestions, the summary plane and chat chunk/digest retrieval at once, with no per-file id list
in the query. ``include_quarantined`` is the quarantine review exemption: search passes
``file_availability.unavailable_list_exempt(bypass)``; chat never passes it (chat is a retrieval
surface, not a review one).
"""

import logging
from typing import Any

from sqlalchemy.orm import Session

from app.core.constants.search import MAX_VISIBLE_COLLECTION_TERMS
from app.db.session_utils import end_read_transaction
from app.db.session_utils import session_or_own
from app.services.search.availability_field import unavailable_term

logger = logging.getLogger(__name__)


def access_filter_clause(
    user_id: int,
    organization_id: int | None,
    *,
    include_quarantined: bool = False,
    db: Session | None = None,
) -> dict[str, Any]:
    """The ``filter`` clause matching the chunks ``user_id`` may read in the tenant scope.

    ``acl AND NOT availability IN (trashed, quarantined)``, or ``NOT trashed`` alone with
    ``include_quarantined``. The ``must_not`` keeps a document written before the
    ``availability`` field existed readable (no value is not unavailable).
    """
    return {
        "bool": {
            "filter": [_acl_clause(user_id, organization_id, db)],
            "must_not": [unavailable_term(include_quarantined=include_quarantined)],
        }
    }


def _acl_clause(user_id: int, organization_id: int | None, db: Session | None) -> dict[str, Any]:
    """Who may read: the per-file term, or it OR the caller's readable organization collections."""
    by_user: dict[str, Any] = {"terms": {"accessible_user_ids": [user_id]}}
    if organization_id is None:
        return by_user

    from app.services.media_collections.collection_visibility import org_readable_collection_ids

    with session_or_own(db) as session:
        collection_ids = org_readable_collection_ids(session, user_id, organization_id)
        end_read_transaction(session)
    if not collection_ids:
        return by_user
    if len(collection_ids) > MAX_VISIBLE_COLLECTION_TERMS:
        logger.warning(
            "User %s can read %d organization collections (cap %d); search falls back to "
            "per-file access only",
            user_id,
            len(collection_ids),
            MAX_VISIBLE_COLLECTION_TERMS,
        )
        return by_user
    return {
        "bool": {
            "should": [by_user, {"terms": {"collection_ids": collection_ids}}],
            "minimum_should_match": 1,
        }
    }
