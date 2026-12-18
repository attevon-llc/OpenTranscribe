"""Which per-user media-source rows a user may use (own, plus shared within a tenant).

The query the MediaCMS protected-media plugin reads its per-user sources through, and the
per-origin uniqueness check the settings endpoints use.
"""

from typing import Any

from app.services.media_sources.user_media_source_queries import list_own_media_sources
from app.services.media_sources.user_media_source_queries import usable_mediacms_sources


def query_user_media_sources(db: Any, user_id: int | None) -> list[Any]:
    """Per-user MediaCMS source rows ``user_id`` may use: own + shared in its tenant.

    Own sources sort first so the user's own credentials take priority. A source
    shared by another user is usable only when owner and user share a tenant — the
    stored credentials are the owner's. With no user there is no tenant to share
    within, so no per-user source is returned.
    """
    if user_id is None:
        return []
    from app.core.capabilities import capability_enabled

    if not capability_enabled("media_sources"):
        # Per-user sources are a surface this deployment has turned off (issue #1109);
        # operator-configured sources still apply.
        return []
    rows: list[Any] = usable_mediacms_sources(db, user_id)
    return rows


def own_source_with_origin(
    db: Any, user_id: int, hostname: str, exclude_id: int | None = None
) -> Any | None:
    """The user's own source whose origin equals ``hostname``'s, other than ``exclude_id``.

    Stored values differ in spelling (legacy rows carry no scheme), so the unique constraint
    on the raw string alone would let one origin be added twice.
    """
    from app.utils.media_origin import same_source_origin

    for other in list_own_media_sources(db, user_id):
        if other.id != exclude_id and same_source_origin(str(other.hostname), hostname):
            return other
    return None
