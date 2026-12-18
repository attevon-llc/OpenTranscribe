"""An ASR config on the wire carries no integer user key (repo rule: integer keys
inside, public UUIDs outside).

``GET /asr-settings`` lists the configs other members of the caller's tenant share, and
each entry carried its owner's integer ``user_id``: every member could read, and
enumerate, other users' primary keys. Owner attribution is ``owner_name``/``owner_role``;
the SPA reads nothing else.
"""

from __future__ import annotations

import uuid
from datetime import UTC
from datetime import datetime
from types import SimpleNamespace

from app.api.endpoints.asr.asr_config_state import _config_to_dict
from app.models.user import User

OWNER_PK = 48213


def _shared_config() -> SimpleNamespace:
    now = datetime.now(UTC)
    return SimpleNamespace(
        id=7,
        uuid=uuid.uuid4(),
        user_id=OWNER_PK,
        name="Team Deepgram",
        provider="deepgram",
        model_name="nova-3",
        base_url=None,
        region=None,
        is_active=True,
        api_key="encrypted",
        access_key_id=None,
        last_tested=None,
        test_status=None,
        test_message=None,
        is_shared=True,
        shared_at=now,
        created_at=now,
        updated_at=now,
    )


def test_a_shared_config_does_not_reveal_its_owners_user_key():
    owner = User(id=OWNER_PK, full_name="Ada Owner", role="user")

    wire = _config_to_dict(_shared_config(), owner=owner, is_own=False)

    assert "user_id" not in wire
    assert OWNER_PK not in wire.values()
    assert wire["owner_name"] == "Ada Owner"
    assert wire["is_own"] is False
