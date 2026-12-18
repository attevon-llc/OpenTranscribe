"""No export builds its file or document name by cutting at the last dot itself (audit D8).

``download_base_name`` is the one place that decides what part of a stored name is the base: a
live recording's title is whole, an uploaded file's extension is dropped. The inline
``rsplit(".", 1)`` copies cut ``Standup 10.30`` to ``Standup 10``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

APP = Path(__file__).resolve().parents[3] / "app"
EXPORT_MODULES = (
    "api/endpoints/summaries/summarization.py",
    "api/endpoints/files/transcript_export.py",
    "api/endpoints/files/subtitles.py",
    "services/transcript_document/build.py",
    "services/privacy/export/collect.py",
)


@pytest.mark.parametrize("module", EXPORT_MODULES)
def test_no_export_module_cuts_a_name_at_its_last_dot_itself(module):
    assert 'rsplit(".", 1)' not in (APP / module).read_text()
