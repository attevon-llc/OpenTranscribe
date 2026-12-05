"""R7: the upgrade never relabels anyone. Every identity column and the event log are unchanged.

Human-named, machine-named, machine-linked and unnamed speakers go through prepare, the three
embed phases, the rebuilds and the re-match (where the machine identity DISAGREES with the
migrated voice). Nothing may change: ``display_name``, ``profile_id``, ``suggested_name``,
``identity_source``, and the ``speaker_identity_event`` count. The catch-up phase is asserted
separately: it only hands the normal matcher what a normal upload would.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from tests.unit._vpu_fakes import drive
from tests.unit._vpu_fakes import install
from tests.unit._vpu_fakes import install_identity_fakes

pytestmark = pytest.mark.unit

_COLUMNS = "id, display_name, profile_id, suggested_name, identity_source, verified"


def _identities(db, ids):
    rows = db.execute(
        text(f"SELECT {_COLUMNS} FROM speaker WHERE id = ANY(CAST(:ids AS integer[])) ORDER BY id"),
        {"ids": list(ids)},
    ).all()
    return [tuple(r) for r in rows]


def _events(db) -> int:
    return int(db.execute(text("SELECT count(*) FROM speaker_identity_event")).scalar_one())


def test_no_phase_changes_an_identity(monkeypatch, db_session, normal_user):
    world = install(monkeypatch, db_session, normal_user.id)
    fakes = install_identity_fakes(world, monkeypatch)
    alice, bob = world.profile("Alice"), world.profile("Bob")
    f1, f2 = world.file(), world.file()
    human = world.speaker(f1, display_name="Alice", profile_id=alice, identity_source="human")
    legacy = world.speaker(f1, display_name="Alice", profile_id=alice)  # NULL reads as human
    machine = world.speaker(f2, display_name="Bob", profile_id=bob, identity_source="voiceprint")
    link = world.speaker(
        f2, display_name="Robert", profile_id=bob, identity_source="voiceprint_link"
    )
    unnamed = world.speaker(f2)
    ids = [s for s, _ in (human, legacy, machine, link, unnamed)]
    # The migrated voice of both machine identities now matches the OTHER profile.
    for _, speaker_uuid in (machine, link):
        fakes.knn[speaker_uuid] = [{"profile_id": alice, "similarity": 0.91}]
    before, events = _identities(db_session, ids), _events(db_session)

    run = world.run()
    drive(world, run, until="catchup")

    assert _identities(db_session, ids) == before, "a phase changed a speaker's identity"
    assert _events(db_session) == events, "a phase wrote an identity event"
    disagreements = {(s, r, c) for s, r, c, _ in world.reviews() if r == "rematch_disagrees"}
    assert disagreements == {
        (machine[0], "rematch_disagrees", alice),
        (link[0], "rematch_disagrees", alice),
    }


def test_catchup_only_hands_the_normal_matcher_unidentified_speakers(
    monkeypatch, db_session, normal_user
):
    world = install(monkeypatch, db_session, normal_user.id)
    fakes = install_identity_fakes(world, monkeypatch)
    pat = world.profile("Pat")
    f = world.file()
    named = world.speaker(f, display_name="Pat", profile_id=pat, identity_source="human")
    unnamed = world.speaker(f)
    run = world.run()
    drive(world, run, until="verify")

    # Files uploaded since the run started (here: the same transaction) get the matcher once,
    # for their unnamed, unlinked speakers only, with their migrated vectors.
    assert fakes.matched == [(f, [unnamed[0]])]
    assert named[0] not in fakes.matched[0][1]
