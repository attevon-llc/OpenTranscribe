"""Every bandit ``exclude_dirs`` entry is a whole path segment, never a bare word.

bandit matches each entry as a SUBSTRING of the file path. A bare ``"tests"`` therefore also
skipped app modules whose name contains it (``api/endpoints/asr_connection_tests.py`` and two
siblings: 0 lines scanned), so the security scan of three outbound-connection endpoints passed
by never looking at them.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[4]


def _unwrapped(entries: list[str]) -> list[str]:
    return [entry for entry in entries if not (entry.startswith("/") and entry.endswith("/"))]


@pytest.mark.unit
def test_bandit_exclude_dirs_are_whole_path_segments() -> None:
    config = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    entries = config["tool"]["bandit"]["exclude_dirs"]
    assert entries, "the bandit table lost its exclude_dirs"
    assert not _unwrapped(entries), f"wrap each entry in slashes: {_unwrapped(entries)}"


@pytest.mark.unit
def test_the_check_rejects_a_bare_word() -> None:
    assert _unwrapped(["tests", "/venv/"]) == ["tests"]
