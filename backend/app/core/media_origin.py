"""Where a file came from, and the one key shape that says "there is no media" (v494, #797).

An uploaded file has media in object storage. An imported transcript (``source_kind = 'import'``)
is a ``MediaFile`` with segments and nothing else, and every surface that needs media asks this
module whether the file has any.

Its ``storage_path`` is NOT NULL (about 90 read sites rely on that), so it holds a **sentinel**
under :data:`NO_MEDIA_PREFIX`. The storage seam (``services/storage/minio_service``) refuses to read a
key under that prefix, so a guard someone forgot fails closed instead of presigning a URL to an
object that does not exist (plan section 12.6, D14).

Pure constants and string helpers, so models, services and the storage seam can all import them.
"""

from __future__ import annotations

from typing import Final

#: ``media_file.source_kind`` values (CHECK ``ck_media_file_source_kind``). ``NULL`` is an upload.
SOURCE_KIND_UPLOAD: Final = "upload"
SOURCE_KIND_IMPORT: Final = "import"
SOURCE_KIND_URL: Final = "url"
SOURCE_KIND_WATCH: Final = "watch"
SOURCE_KINDS: Final = (SOURCE_KIND_UPLOAD, SOURCE_KIND_IMPORT, SOURCE_KIND_URL, SOURCE_KIND_WATCH)

#: Storage keys that begin with this name no object. No reader may be given one.
NO_MEDIA_PREFIX: Final = "no-media/"

#: Deliberately not ``audio/*`` or ``video/*`` (a MIME type claiming media invites a player to
#: try), and distinct from the eval injector's ``text/vnd.opentranscribe.injected-transcript``.
IMPORTED_CONTENT_TYPE: Final = "text/vnd.opentranscribe.imported-transcript"


def no_media_storage_path(user_id: int, file_id: int) -> str:
    """The sentinel ``storage_path`` of an imported file: shaped like a key, never an object."""
    return f"{NO_MEDIA_PREFIX}user_{user_id}/file_{file_id}.imported"


def is_no_media_key(object_name: str | None) -> bool:
    """Whether ``object_name`` is a media-less sentinel rather than a storage key."""
    return bool(object_name) and str(object_name).startswith(NO_MEDIA_PREFIX)


def has_media(source_kind: str | None) -> bool:
    """Whether a file with this ``source_kind`` has media in object storage.

    Only an imported transcript has none; ``NULL`` is an upload.
    """
    return source_kind != SOURCE_KIND_IMPORT
