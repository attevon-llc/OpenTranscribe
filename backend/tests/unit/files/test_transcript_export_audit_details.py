"""The ``content.export`` event says whether the exported copy carries the AI summary."""

from __future__ import annotations

import pytest

from app.api.endpoints.files.transcript_export import _export_audit_details

pytestmark = pytest.mark.unit


def test_a_copy_with_a_summary_is_recorded_as_including_it():
    assert _export_audit_details("md", {"title": "x"}) == {
        "surface": "transcript",
        "format": "md",
        "file_count": 1,
        "include_summary": True,
    }


@pytest.mark.parametrize("fmt", ["txt", "md"])
def test_a_copy_without_a_summary_is_recorded_as_not_including_it(fmt):
    assert _export_audit_details(fmt, None)["include_summary"] is False
