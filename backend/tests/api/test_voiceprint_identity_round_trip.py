"""Hiding a voice-made identity and restoring it changes nothing in the database (#1280, D6).

An auto-accepted voice match is stored exactly like a person's confirmation except for
``identity_source = 'voiceprint'``. Turning the instance's voiceprint switch off must hide it
from every surface that prints a name (file detail, the speaker list, an export, the chunk
index label) without touching the row, and turning it back on must show it again: the row's
identity columns are byte-identical before, during and after.
"""

from __future__ import annotations

import pytest
from fastapi import status
from sqlalchemy import text

from app.services.privacy import policy
from tests.fixtures.privacy_switches import set_instance_switch
from tests.fixtures.provenance_world import ALICE
from tests.fixtures.provenance_world import build_world

pytestmark = [
    pytest.mark.usefixtures("speaker_os_seams"),
    pytest.mark.xdist_group("privacy_system_settings"),
]

_IDENTITY_COLUMNS = (
    "display_name, verified, profile_id, identity_source, suggested_name, "
    "suggestion_source, confidence, resolved_display_name"
)


@pytest.fixture(autouse=True)
def _reset_ceiling():
    policy.reset_privacy_ceiling_resolver()
    yield
    policy.reset_privacy_ceiling_resolver()


def _stored(db_session, speaker_id: int) -> tuple:
    db_session.expire_all()
    row = db_session.execute(
        text(f"SELECT {_IDENTITY_COLUMNS} FROM speaker WHERE id = :id"), {"id": speaker_id}
    ).one()
    return tuple(row)


def _surfaces(actor, world, db_session) -> dict[str, str]:
    """What each name-printing surface says about the voiceprint-named speaker."""
    from app.services.privacy.gates import voiceprints_allowed
    from app.tasks.search.search_indexing_task import resolve_chunk_speaker_name

    detail = actor.get(f"/api/files/{world.file.uuid}")
    speakers = actor.get("/api/speakers")
    export = actor.get(f"/api/files/{world.file.uuid}/export?format=txt")
    for response in (detail, speakers, export):
        assert response.status_code == status.HTTP_200_OK, response.text
    db_session.expire_all()
    indexed = resolve_chunk_speaker_name(
        world.alice, voiceprint_names=voiceprints_allowed(world.file.id, db_session)
    )
    return {
        "detail": detail.text,
        "speakers": speakers.text,
        "export": export.text,
        "index": indexed,
    }


def test_hide_then_restore_leaves_the_row_byte_identical(as_owner):
    world = build_world(as_owner.db, as_owner.user)
    as_owner.db.commit()
    before = _stored(as_owner.db, world.alice.id)
    assert before[3] == "voiceprint" and before[0] == ALICE

    shown = _surfaces(as_owner, world, as_owner.db)
    assert all(ALICE in surface for surface in shown.values()), shown.keys()

    set_instance_switch(as_owner.db, "voiceprints", False)
    during = _stored(as_owner.db, world.alice.id)
    hidden = _surfaces(as_owner, world, as_owner.db)

    assert during == before
    for name, surface in hidden.items():
        assert ALICE not in surface, f"{name} still prints the hidden name"
    assert hidden["index"] == "SPEAKER_00"

    set_instance_switch(as_owner.db, "voiceprints", True)
    restored = _surfaces(as_owner, world, as_owner.db)

    assert _stored(as_owner.db, world.alice.id) == before
    assert all(ALICE in surface for surface in restored.values())
