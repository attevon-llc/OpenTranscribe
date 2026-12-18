"""``is_unfinished_upload`` decides between destroying a PENDING row and trashing it.

Its docstring promises that any doubt (a storage error) reads as finished, so the file is trashed
rather than destroyed. A storage answering with something that is not S3 XML (a proxy's HTML 404, a
captive portal) raises ``minio.error.InvalidResponseError``, which is not an ``S3Error``, and the
check let it propagate into a 500 on ``DELETE /api/files/{uuid}``.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from minio.error import InvalidResponseError
from minio.error import ServerError

from app.models.media import MediaFile
from app.services.files import file_route_queries


def _pending_row() -> MediaFile:
    return MediaFile(id=1, storage_path="user_1/file_1")


def _db_without_segments() -> MagicMock:
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = None
    return db


@pytest.mark.parametrize(
    "error",
    [
        InvalidResponseError(404, "text/html", "<html>not found</html>"),
        ServerError("boom", 502),
        OSError("connection reset"),
    ],
    ids=["non-xml-answer", "server-error", "os-error"],
)
def test_a_storage_that_cannot_answer_reads_as_finished_not_as_an_error(monkeypatch, error):
    def _raise(_name: str) -> int | None:
        raise error

    monkeypatch.setattr("app.services.storage.minio_service.object_exists_and_size", _raise)

    assert file_route_queries.is_unfinished_upload(_db_without_segments(), _pending_row()) is False


def test_a_confirmed_absent_object_is_an_unfinished_upload(monkeypatch):
    monkeypatch.setattr(
        "app.services.storage.minio_service.object_exists_and_size", lambda _name: None
    )

    assert file_route_queries.is_unfinished_upload(_db_without_segments(), _pending_row()) is True
