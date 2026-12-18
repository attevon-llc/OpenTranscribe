"""One table of media extensions, owned by ``utils.file_validation`` (U-11).

Three copies disagreed: recovery re-ingested 14 extensions, watch sources knew ``.m4v``/``.ts``/
``.oga`` and upload validation accepted more still. So a ``.m4v``, ``.ts`` or ``.wma`` that
upload accepted was never re-ingested by storage recovery. The engine sniffs the container and
keeps no list, so the validator's table is the only one that decides.
"""

from __future__ import annotations

import pytest

from app.services.storage import storage_recovery_service
from app.utils import file_validation
from app.utils import media_types


def test_recovery_uses_the_validators_table_itself():
    assert storage_recovery_service.MEDIA_EXTENSIONS is file_validation.MEDIA_EXTENSIONS


@pytest.mark.parametrize("ext", [".m4v", ".ts", ".wma", ".aif", ".mpg", ".ac3", ".amr", ".3gp"])
def test_recovery_reingests_what_upload_accepts(ext):
    assert ext in storage_recovery_service.MEDIA_EXTENSIONS


def test_every_extension_the_mime_fallback_knows_is_a_media_extension():
    assert media_types._FALLBACK_BY_EXT, "the fallback map is empty"
    unknown = set(media_types._FALLBACK_BY_EXT) - file_validation.MEDIA_EXTENSIONS
    assert not unknown


def test_the_guessed_media_type_does_not_depend_on_the_images_mime_database(monkeypatch):
    """A slim image has no ``/etc/mime.types``; the fallback table answers for the extensions."""
    monkeypatch.setattr("mimetypes.guess_type", lambda *_a, **_k: (None, None))

    assert media_types.guess_media_mime("talk.m4a") == "audio/mp4"
    assert media_types.guess_media_mime("TALK.M4V") == "video/mp4"
    assert media_types.guess_media_mime("notes.txt") is None
