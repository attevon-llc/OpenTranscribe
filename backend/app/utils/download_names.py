"""What a stored recording is called and what format its bytes are in, for downloads.

An uploaded file's ``filename`` is a file name, so its extension says what the bytes are. A live
recording's ``filename`` is the session's title (no extension, or a dotted one such as
``Standup 10.30``), and its bytes are ``live/<uuid>/audio.flac``: the stored object, not the
title, names the format.
"""

from __future__ import annotations

from app.utils.media_types import file_extension
from app.utils.media_types import normalize_media_content_type

_EXTENSION_BY_CONTENT_TYPE = {
    "audio/mpeg": ".mp3",
    "audio/wav": ".wav",
    "audio/flac": ".flac",
}


def stored_extension(storage_path: str | None, content_type: str | None) -> str:
    """The extension (with its dot) of the stored bytes: the object key's, else the type's, else ``""``.

    The type is read only when there is no key yet; a key that has no extension stays unnamed.
    """
    if storage_path:
        return file_extension(storage_path)
    return _EXTENSION_BY_CONTENT_TYPE.get(normalize_media_content_type(content_type) or "", "")


def download_base_name(filename: str, *, live: bool) -> str:
    """A download's name before its extension.

    A live recording's title is the whole base: cutting at its last dot would turn
    ``Standup 10.30`` into ``Standup 10``.
    """
    if live or "." not in filename:
        return filename
    return filename.rsplit(".", 1)[0]


def original_download_name(
    filename: str, *, live: bool, storage_path: str | None, content_type: str | None
) -> str:
    """The name the original bytes are saved under.

    An uploaded file's name already ends in its extension. A live recording's title does not, so
    the stored object's extension is added.
    """
    if not live:
        return filename
    extension = stored_extension(storage_path, content_type)
    if not extension or filename.lower().endswith(extension):
        return filename
    return f"{filename}{extension}"
