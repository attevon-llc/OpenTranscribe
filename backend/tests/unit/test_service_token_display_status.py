"""The status label an administrator sees for a token (issue #1393)."""

from __future__ import annotations

from datetime import UTC
from datetime import datetime
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from app.services.accounts.service_token_service import display_status

_NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)


def _token(**over: Any) -> Any:
    base: dict[str, Any] = {
        "revoked_at": None,
        "replaced_by_id": None,
        "expires_at": _NOW + timedelta(days=60),
    }
    base.update(over)
    return SimpleNamespace(**base)


@pytest.mark.parametrize(
    ("over", "expected"),
    [
        ({}, "active"),
        ({"expires_at": _NOW + timedelta(days=14)}, "expiring_soon"),
        ({"expires_at": _NOW + timedelta(days=15)}, "active"),
        ({"expires_at": _NOW}, "expired"),
        ({"revoked_at": _NOW}, "revoked"),
        ({"revoked_at": _NOW, "replaced_by_id": 9}, "rotated"),
        ({"replaced_by_id": 9}, "rotated"),
        ({"replaced_by_id": 9, "expires_at": _NOW - timedelta(hours=1)}, "rotated"),
        ({"expires_at": (_NOW + timedelta(days=60)).replace(tzinfo=None)}, "active"),
    ],
)
def test_display_status(over, expected) -> None:
    assert display_status(_token(**over), _NOW) == expected
