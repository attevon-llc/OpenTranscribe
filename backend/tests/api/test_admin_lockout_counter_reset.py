"""``POST /api/admin/locked-accounts/{identifier}/reset`` clears the progressive counters.

The service behind it is covered in ``tests/unit/auth/test_lockout_admin_surface.py``; this pins
the route: who may call it, the 404 for an identifier with no record (nothing written), that
the counters go to zero while an in-progress lock stays (J-A1), and that the reset is audited.
"""

from __future__ import annotations

import json
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any
from unittest.mock import patch

from app.auth import lockout
from app.auth.lockout import LockoutRecord

ACCOUNT = "lockedaccount"
UNKNOWN = "nobodyhere"


def _seed(store, identifier: str, **fields) -> None:
    record = LockoutRecord(identifier=identifier, **fields)
    store.set(lockout._lockout_key(identifier), json.dumps(record.to_dict()))


def _stored(store, identifier: str) -> dict[str, Any]:
    record: dict[str, Any] = json.loads(store.get(lockout._lockout_key(identifier)))
    return record


def test_a_reset_clears_the_counters_and_keeps_an_active_lock(
    client, admin_token_headers, memory_store
) -> None:
    until = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    _seed(memory_store, ACCOUNT, failed_attempts=4, lockout_count=3, locked_until=until)

    with patch("app.api.endpoints.accounts.admin_accounts.audit_logger.log") as audit:
        response = client.post(
            f"/api/admin/locked-accounts/{ACCOUNT}/reset", headers=admin_token_headers
        )

    assert response.status_code == 200, response.text
    assert response.json() == {
        "success": True,
        "identifier": ACCOUNT,
        "previous_lockout_count": 3,
        "was_locked": True,
        "unlocked": False,
    }
    stored = _stored(memory_store, ACCOUNT)
    assert stored["failed_attempts"] == 0 and stored["lockout_count"] == 0
    assert stored["locked_until"] == until, (
        "the single unlock verb stays POST /admin/users/.../unlock"
    )
    [call] = audit.call_args_list
    assert call.kwargs["details"] == {"previous_lockout_count": 3, "was_locked": True}


def test_an_identifier_with_no_record_is_a_404_and_writes_nothing(
    client, admin_token_headers, memory_store
) -> None:
    response = client.post(
        f"/api/admin/locked-accounts/{UNKNOWN}/reset", headers=admin_token_headers
    )

    assert response.status_code == 404
    assert memory_store.get(lockout._lockout_key(UNKNOWN)) is None


def test_a_plain_user_cannot_reset_a_lockout_counter(
    client, user_token_headers, memory_store
) -> None:
    _seed(memory_store, ACCOUNT, failed_attempts=2, lockout_count=1)

    response = client.post(
        f"/api/admin/locked-accounts/{ACCOUNT}/reset", headers=user_token_headers
    )

    assert response.status_code == 403
    assert _stored(memory_store, ACCOUNT)["lockout_count"] == 1
