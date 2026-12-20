"""Shared driver for the tests that hold an engine golden to its NLTK generator.

The generators under ``scripts/engine/fixtures`` read NLTK, which the backend no longer
installs, so each check skips where NLTK is absent and runs on the host that regenerates.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[4]
FIXTURES = REPO / "scripts" / "engine" / "fixtures"
TIMEOUT_S = 300


def require_nltk() -> None:
    """Skip the calling test where the generator's NLTK is not installed."""
    pytest.importorskip(
        "nltk", reason="needs nltk: the generator reads NLTK and the backend no longer installs it"
    )


def check(generator: str, *extra: str) -> subprocess.CompletedProcess[str]:
    """Run ``<generator> --check`` and return the finished process."""
    return subprocess.run(
        [sys.executable, str(FIXTURES / generator), "--check", *extra],
        capture_output=True,
        text=True,
        timeout=TIMEOUT_S,
        check=False,
        cwd=REPO,
    )
