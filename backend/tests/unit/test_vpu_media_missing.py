"""A missing object skips the file's speakers and keeps every row, name and link.

A review is created only for speakers that carry an identity; unnamed ones are counted.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from tests.unit.support._vpu_fakes import V5
from tests.unit.support._vpu_fakes import drive
from tests.unit.support._vpu_fakes import install
from tests.unit.support._vpu_fakes import install_identity_fakes

pytestmark = pytest.mark.unit


def test_missing_media_is_skipped_with_reviews_only_for_identities(
    monkeypatch, db_session, normal_user
):
    world = install(monkeypatch, db_session, normal_user.id)
    install_identity_fakes(world, monkeypatch)
    pat = world.profile("Pat")
    f = world.file(with_media=False)
    named, named_uuid = world.speaker(
        f, display_name="Pat", profile_id=pat, identity_source="human"
    )
    unnamed, _ = world.speaker(f)
    before = db_session.execute(
        text(
            "SELECT id, display_name, profile_id FROM speaker WHERE media_file_id = :f ORDER BY id"
        ),
        {"f": f},
    ).all()
    run = world.run()
    drive(world, run, until="rebuild_clusters")

    items = world.items(run)
    assert items[named] == ("skipped_media_missing", "media_missing")
    assert items[unnamed] == ("skipped_media_missing", "media_missing")
    assert [(s, r) for s, r, _, _ in world.reviews()] == [(named, "media_missing")]
    assert named_uuid not in world.os.docs[V5] and world.engine.calls == []
    after = db_session.execute(
        text(
            "SELECT id, display_name, profile_id FROM speaker WHERE media_file_id = :f ORDER BY id"
        ),
        {"f": f},
    ).all()
    assert after == before
    totals = world.reload(run).totals
    assert (
        totals["skipped_media_missing"] == 2
        and totals["by_phase"]["1"]["skipped_media_missing"] == 2
    )
