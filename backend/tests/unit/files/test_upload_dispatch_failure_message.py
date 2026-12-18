"""``_mark_upload_dispatch_failed`` persists a consistent ``last_error_message``.

A DomainError replaced the HTTPException that used to flow here; ``str(exc)`` keeps the
"<status>: " prefix the stored text has always had, whereas ``.message`` is the bare detail.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from app.core.exceptions import ASRConfigurationError
from app.core.exceptions import InvalidInputError
from app.services.files import upload_dispatch


def _db_with_row(row):
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = row
    return db


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (InvalidInputError("bad input"), "400: bad input"),
        (HTTPException(status_code=400, detail="bad input"), "400: bad input"),
        (ASRConfigurationError("no model"), "no model"),
        (RuntimeError("boom"), "boom"),
    ],
)
def test_stored_message(monkeypatch, exc, expected):
    monkeypatch.setattr(
        "app.services.files.file_status.update_media_file_status", lambda *a, **k: None
    )
    monkeypatch.setattr(upload_dispatch, "send_ws_event_for_file", lambda *a, **k: True)
    row = SimpleNamespace(
        last_error_message=None,
        uuid="u-1",
        filename="f.wav",
        file_size=1,
        content_type="audio/wav",
        duration=None,
        id=1,
        status="error",
        upload_time=None,
    )

    upload_dispatch._mark_upload_dispatch_failed(_db_with_row(row), 1, 1, exc)

    assert row.last_error_message == expected
