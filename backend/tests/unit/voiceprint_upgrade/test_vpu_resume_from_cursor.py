"""A step that dies after writing vectors and before its write session is simply done again.

The items stay ``pending`` (the write session never ran), the next step reclaims the same file,
the vectors are overwritten by speaker uuid (no duplicate), the totals stay exact and the cursor
only moves forward.
"""

from __future__ import annotations

import pytest

from app.services.voiceprint_upgrade import embed_phase
from app.services.voiceprint_upgrade.runner import run_one_step
from tests.unit.support._vpu_fakes import V5
from tests.unit.support._vpu_fakes import drive
from tests.unit.support._vpu_fakes import install
from tests.unit.support._vpu_fakes import install_identity_fakes

pytestmark = pytest.mark.unit


def test_a_crash_between_the_write_and_the_commit_is_redone_exactly(
    monkeypatch, db_session, normal_user
):
    world = install(monkeypatch, db_session, normal_user.id)
    install_identity_fakes(world, monkeypatch)
    older = world.file()
    newer = world.file()
    a = world.speaker(older)
    b = world.speaker(newer)
    c = world.speaker(newer)
    run = world.run()
    drive(world, run, until="embed_3")

    real_commit = embed_phase._commit
    crashed: list[int] = []

    def crash_once(out, fingerprint):
        if not crashed:
            crashed.append(out.file.id)
            raise RuntimeError("worker lost after the bulk write")
        real_commit(out, fingerprint)

    monkeypatch.setattr(embed_phase, "_commit", crash_once)
    with pytest.raises(RuntimeError):
        run_one_step(run.uuid)
    assert crashed == [newer], "newest file first"
    assert world.items(run)[b[0]] == ("pending", None), "the crash left the items pending"
    writes_before = len([o for o in world.tracker.observations if o[0] == "opensearch.bulk_write"])

    cursors = []
    for _ in range(10):
        current = world.reload(run)
        if current.phase != "embed_3":
            break
        cursors.append(current.cursor)
        run_one_step(run.uuid)

    after = world.reload(run)
    assert {sid: world.items(run)[sid] for sid, _ in (a, b, c)} == {
        a[0]: ("done", None),
        b[0]: ("done", None),
        c[0]: ("done", None),
    }
    assert sorted(k for k in world.os.docs[V5]) == sorted(u for _, u in (a, b, c))
    assert after.totals["done"] == 3 and after.totals["by_phase"]["3"]["done"] == 3
    writes = len([o for o in world.tracker.observations if o[0] == "opensearch.bulk_write"])
    assert writes - writes_before == 2, "one write per file after the crash"
    orders = [c_["file_order"] for c_ in cursors if c_ and "file_order" in c_]
    assert orders == sorted(orders), "the cursor moved backwards"
