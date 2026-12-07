"""Where a file came from, and the one key shape that says "there is no media" (v494, #797).

An uploaded file has media in object storage. An imported transcript (``source_kind = 'import'``)
is a ``MediaFile`` with segments and nothing else, and every surface that needs media asks this
module whether the file has any.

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
