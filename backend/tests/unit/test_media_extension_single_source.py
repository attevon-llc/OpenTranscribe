"""One table of media extensions, owned by ``utils.file_validation`` (U-11).

Three copies disagreed: recovery re-ingested 14 extensions, watch sources knew ``.m4v``/``.ts``/
``.oga`` and upload validation accepted more still. So a ``.m4v``, ``.ts`` or ``.wma`` that
upload accepted was never re-ingested by storage recovery. The engine sniffs the container and
keeps no list, so the validator's table is the only one that decides.
"""

from __future__ import annotations

import pytest

from app.services import storage_recovery_service
from app.services.watch_sources import processing
from app.utils import file_validation


def test_recovery_uses_the_validators_table_itself():
    assert storage_recovery_service.MEDIA_EXTENSIONS is file_validation.MEDIA_EXTENSIONS


@pytest.mark.parametrize("ext", [".m4v", ".ts", ".wma", ".aif", ".mpg", ".ac3", ".amr", ".3gp"])
def test_recovery_reingests_what_upload_accepts(ext):
    assert ext in storage_recovery_service.MEDIA_EXTENSIONS


def test_every_extension_the_watch_mime_fallback_knows_is_a_media_extension():
    assert processing._MIMETYPES_MISS_FALLBACK_BY_EXT, "the fallback map is empty"
    unknown = set(processing._MIMETYPES_MISS_FALLBACK_BY_EXT) - file_validation.MEDIA_EXTENSIONS
    assert not unknown
