"""The 0.7.0 upgrade page never states a migration range end that is not the chain's head.

The page said the database "migrates v457 to v497" after the chain had grown to v525, because the
end of the range was typed in by hand (D-050, F14). Version facts are derived (scripts/release/
CLAUDE.md): the page now names no head at all, and this fails if a hand-typed one comes back
that is not the head ``alembic-head.py`` derives from the ``down_revision`` graph.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[4]
_PAGE = _REPO / "docs-site" / "docs" / "operations" / "upgrading-to-0-7-0.md"
# "v457 to v497", "`v457` (0.6.1) to `v497`": a range whose end is a revision number.
_RANGE_END = re.compile(r"\bto\s+`?(v\d{3,})\b")


def _head_prefix() -> str:
    head = subprocess.run(
        [
            "python3",
            str(_REPO / "scripts/release-tests/lib/alembic-head.py"),
            str(_REPO / "backend"),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    ).stdout.strip()
    return head.split("_", 1)[0]


def test_every_migration_range_on_the_page_ends_at_the_head():
    head = _head_prefix()
    stale = [end for end in _RANGE_END.findall(_PAGE.read_text(encoding="utf-8")) if end != head]
    assert stale == [], f"{_PAGE.name} ends a migration range at {stale}; the head is {head}"


def test_the_range_pattern_finds_a_hand_typed_end():
    """Non-vacuity: the pattern matches the shape the stale text had."""
    old = "the database migrates v457 to v497 in one step; `v457` (0.6.1) to `v497`;"
    assert _RANGE_END.findall(old) == ["v497", "v497"]
