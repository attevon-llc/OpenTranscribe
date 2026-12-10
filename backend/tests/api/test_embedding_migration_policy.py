"""The admin embedding migration status and the voiceprint switches (#1280, plan D5, D8 and Q3).

A migration writes voiceprints, so a scope whose switch is off is skipped, and the status tells
the admin so (``policy_skipped``). The v3-to-v4 ``/start`` route went with the in-process
embedding model (ed82fe1cf); voiceprints are re-embedded through the engine by the v5 upgrade,
which applies the same switches per file (``services/voiceprint_upgrade/embed_phase.py``).
"""

from __future__ import annotations

import pytest
from fastapi import status

from tests.fixtures.privacy_switches import set_instance_switch

pytestmark = [
    pytest.mark.usefixtures("migration_state_store"),
    pytest.mark.xdist_group("privacy_system_settings"),
]

EMBEDDING = "/api/embeddings/migration"


def test_the_status_warns_before_a_start_when_a_switch_is_off(
    client, super_admin_token_headers, db_session
):
    set_instance_switch(db_session, "voiceprints", False)

    response = client.get(f"{EMBEDDING}/status", headers=super_admin_token_headers)

    assert response.status_code == status.HTTP_200_OK, response.text
    skipped = response.json()["policy_skipped"]
    assert skipped["files_skipped"] == skipped["files_total"]
    assert skipped["locked_by"] == ([] if skipped["files_total"] == 0 else ["instance"])
