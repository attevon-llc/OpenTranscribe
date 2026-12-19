"""``GET /api/admin/locked-accounts`` survives an unreadable lockout record.

Wave Dec-13 (browser step): one ``{}`` value under a ``lockout:`` key made this route answer
500 (``LockoutRecord.__init__() missing 1 required positional argument: 'identifier'``), so
User Management showed "Could not read lockout state" for every account. The route now lists
the readable records and reports how many it skipped.
"""

from __future__ import annotations

import json
from datetime import UTC
from datetime import datetime
from datetime import timedelta

from app.auth import lockout
from app.auth.lockout import LockoutRecord


def test_a_malformed_record_beside_a_locked_one_lists_the_locked_one(
    client, admin_token_headers, memory_store
) -> None:
    until = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    valid = LockoutRecord(identifier="locked@example.com", failed_attempts=5, locked_until=until)
    memory_store.set(lockout._lockout_key("locked@example.com"), json.dumps(valid.to_dict()))
    memory_store.set(lockout._lockout_key("broken@example.com"), "{}")

    response = client.get("/api/admin/locked-accounts?limit=50", headers=admin_token_headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert [a["identifier"] for a in body["accounts"]] == ["locked@example.com"]
    assert body["accounts"][0]["is_locked"] is True
    assert body["malformed_records"] == 1
    assert body["store_backend"] == "memory"
