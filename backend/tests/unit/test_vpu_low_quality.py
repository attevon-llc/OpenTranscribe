"""A vector below the quality floor is not written; the speaker gets a ``low_quality`` review."""

from __future__ import annotations

import pytest

from tests.unit.support._vpu_fakes import V5
from tests.unit.support._vpu_fakes import drive
from tests.unit.support._vpu_fakes import install
from tests.unit.support._vpu_fakes import install_identity_fakes

pytestmark = pytest.mark.unit


def test_below_the_floor_is_reviewed_not_written_and_left_out_of_the_profile(
    monkeypatch, db_session, normal_user
):
    world = install(monkeypatch, db_session, normal_user.id)
    fakes = install_identity_fakes(world, monkeypatch)
    pat = world.profile("Pat")
    f = world.file()
    muddy, muddy_uuid = world.speaker(
        f, display_name="Pat", profile_id=pat, identity_source="human"
    )
    clear, clear_uuid = world.speaker(
        f, display_name="Pat", profile_id=pat, identity_source="human"
    )
    world.engine.quality[muddy_uuid] = 0.20  # the provisional floor is 0.35 raw cosine
    run = world.run()
    drive(world, run, until="rebuild_profiles_1")

    items = world.items(run)
    assert items[muddy] == ("review", "low_quality") and items[clear] == ("done", None)
    assert muddy_uuid not in world.os.docs[V5] and clear_uuid in world.os.docs[V5]
    (review,) = world.reviews()
    assert review[:2] == (muddy, "low_quality") and review[3] == pytest.approx(0.20)
    # The profile rebuild averages what is in v5, and the muddy voice is not there.
    drive(world, run, until="embed_2")
    assert any(pat in impact.profile_ids for impact in fakes.reconciled)


def test_a_vector_without_a_quality_figure_is_below_the_floor(monkeypatch, db_session, normal_user):
    """Fail closed: an unmeasured voice is reviewed, never written (one window gives no figure)."""
    world = install(monkeypatch, db_session, normal_user.id)
    install_identity_fakes(world, monkeypatch)
    sid, suuid = world.speaker(world.file())
    world.engine.quality[suuid] = None
    run = world.run()
    drive(world, run, until="rebuild_clusters")

    assert world.items(run)[sid] == ("review", "low_quality")
    assert suuid not in world.os.docs[V5]
    assert [(s, r) for s, r, _, _ in world.reviews()] == [(sid, "low_quality")]
