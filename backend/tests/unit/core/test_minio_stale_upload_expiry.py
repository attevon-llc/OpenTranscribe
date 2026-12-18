"""The bundled store's unfinished-upload deadline must outlast the longest live session.

The engine writes a live session's archive as one multipart upload (``persist.rs``). MinIO
removes an upload older than ``api stale_uploads_expiry`` counted from its initiation, and
lifecycle rules cannot act on multipart uploads
(https://docs.min.io/aistor/administration/object-lifecycle-management/lifecycle-rule-patterns/).
A session longer than the expiry would lose its archive mid-session (the live archive design notes, defect D5), so the value is pinned in compose
where the deadline is visible, and guarded here against the longest allowed recording.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.core.constants.accounts import VALID_RECORDING_DURATIONS
from tests.fixtures.env_documented import reference_default

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
_SETTING = re.compile(
    r"MINIO_API_STALE_UPLOADS_EXPIRY=\$\{MINIO_API_STALE_UPLOADS_EXPIRY:-([0-9a-z]+)\}"
)
_DURATION = re.compile(r"^(\d+)([smh])$")
_UNIT_S = {"s": 1, "m": 60, "h": 3600}
#: Sweeper cadence and downtime allowance on top of the longest session.
_HEADROOM_S = 3600


def _default_expiry_s() -> int:
    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    match = _SETTING.search(compose)
    assert match, "docker-compose.yml must set MINIO_API_STALE_UPLOADS_EXPIRY on the minio service"
    parsed = _DURATION.match(match.group(1))
    assert parsed, f"unparseable duration {match.group(1)!r} (use e.g. 24h)"
    return int(parsed.group(1)) * _UNIT_S[parsed.group(2)]


def test_expiry_is_set_explicitly_and_outlasts_the_longest_session():
    longest_session_s = max(VALID_RECORDING_DURATIONS) * 60
    assert _default_expiry_s() >= longest_session_s + _HEADROOM_S


def test_expiry_is_documented_in_env_example():
    """Documented, with the compose default, on the generated env reference page (plan 04
    ENV-3 moved it out of the short ``.env.example``)."""
    assert reference_default("MINIO_API_STALE_UPLOADS_EXPIRY") == "24h"
