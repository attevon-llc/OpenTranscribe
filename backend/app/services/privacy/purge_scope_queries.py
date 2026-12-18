"""The SQL conditions a :class:`purge_scope.PurgeScope` of the id and tenant kinds hands out.

Builds conditions and runs nothing. A ``files`` scope's ids are bound as ONE ``id = ANY(array)``
instead of ``IN (...)`` lists cut into chunks. The ``profile`` kind is
:mod:`app.services.privacy.purge_profile_scope_queries`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from typing import Any

from sqlalchemy import select

from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.services.privacy.purge_queries import id_in

if TYPE_CHECKING:
    from app.services.privacy.purge_scope import PurgeScope


def files_by_id(file_ids: tuple[int, ...]) -> list[Any]:
    """The ``MediaFile`` rows of a ``files`` scope."""
    return [id_in(MediaFile.id, file_ids)]


def speakers_of_scope_files(scope: PurgeScope) -> list[Any]:
    """The speakers whose FILE ``scope.sql_filters(MediaFile)`` selects."""
    return [Speaker.media_file_id.in_(select(MediaFile.id).where(*scope.sql_filters(MediaFile)))]
