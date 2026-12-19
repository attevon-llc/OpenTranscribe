"""Inner test-harness bounds sit below pytest's own, so a failure names its cause first.

pytest-timeout (``--timeout`` in pyproject addopts) kills a hung test with a generic timeout. The
template-database migration and the index-build lock wait are inner bounds that fail with their own
message, so they must trip before the outer one: MIGRATE_TIMEOUT_S < BUILD_LOCK_TIMEOUT < --timeout.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from tests.fixtures import db_template

_PYPROJECT = Path(__file__).resolve().parents[3] / "pyproject.toml"


def _pytest_timeout_s() -> int:
    addopts = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))["tool"]["pytest"][
        "ini_options"
    ]["addopts"]
    match = re.search(r"--timeout=(\d+)\b", addopts)
    assert match, "pyproject addopts no longer sets --timeout"
    return int(match.group(1))


def _lock_timeout_s() -> int:
    match = re.fullmatch(r"(\d+)s", db_template.BUILD_LOCK_TIMEOUT)
    assert match, (
        f"BUILD_LOCK_TIMEOUT is not a whole number of seconds: {db_template.BUILD_LOCK_TIMEOUT!r}"
    )
    return int(match.group(1))


def test_the_migration_bound_trips_before_the_lock_wait() -> None:
    assert _lock_timeout_s() > db_template.MIGRATE_TIMEOUT_S


def test_the_lock_wait_trips_before_pytest_timeout() -> None:
    assert _lock_timeout_s() < _pytest_timeout_s()
