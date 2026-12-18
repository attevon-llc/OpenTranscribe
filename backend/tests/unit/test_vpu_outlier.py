"""A human-linked member far from its rebuilt profile gets an ``outlier`` review, label kept.

Both vectors are unit length, so ``numpy.dot`` is already raw cosine; nothing converts it.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from tests.unit.support._vpu_fakes import V5
from tests.unit.support._vpu_fakes import drive
from tests.unit.support._vpu_fakes import install
from tests.unit.support._vpu_fakes import install_identity_fakes

pytestmark = pytest.mark.unit


def _profile_doc(world, profile_id: int, vector: list[float]) -> None:
    profile_uuid = world.db.execute(
        text("SELECT uuid FROM speaker_profile WHERE id = :p"), {"p": profile_id}
    ).scalar_one()
    world.os.docs[V5][f"profile_{profile_uuid}"] = {"embedding": vector, "document_type": "profile"}


def _at_cosine(base: list[float], cosine: float) -> list[float]:
    """A unit vector at exactly ``cosine`` from the unit vector ``base``."""
    other = [0.0] * len(base)
    # A vector orthogonal to base: rotate two coordinates.
    other[0], other[1] = -base[1], base[0]
    norm = (other[0] ** 2 + other[1] ** 2) ** 0.5
    other = [v / norm for v in other]
    sine = (1 - cosine**2) ** 0.5
    return [cosine * b + sine * o for b, o in zip(base, other, strict=True)]


def test_a_member_at_raw_cosine_030_is_an_outlier_and_keeps_its_label(
    monkeypatch, db_session, normal_user
):
    world = install(monkeypatch, db_session, normal_user.id)
    install_identity_fakes(world, monkeypatch)
    pat = world.profile("Pat")
    far_id, far_uuid = world.speaker(
        world.file(), display_name="Pat", profile_id=pat, identity_source="human"
    )
    near_id, near_uuid = world.speaker(world.file(), display_name="Pat", profile_id=pat)
    run = world.run()
    drive(world, run, until="rematch")
    _profile_doc(world, pat, world.os.docs[V5][near_uuid]["embedding"])
    world.os.docs[V5][far_uuid]["embedding"] = _at_cosine(
        world.os.docs[V5][near_uuid]["embedding"], 0.30
    )
    drive(world, run, until="catchup")

    (review,) = world.reviews()
    assert review[:3] == (far_id, "outlier", None) and review[3] == pytest.approx(0.30, abs=1e-4)
    row = db_session.execute(
        text("SELECT display_name, profile_id FROM speaker WHERE id = :s"), {"s": far_id}
    ).one()
    assert tuple(row) == ("Pat", pat)


def test_a_member_close_to_its_profile_is_left_alone(monkeypatch, db_session, normal_user):
    world = install(monkeypatch, db_session, normal_user.id)
    install_identity_fakes(world, monkeypatch)
    pat = world.profile("Pat")
    _, uuid_ = world.speaker(
        world.file(), display_name="Pat", profile_id=pat, identity_source="human"
    )
    run = world.run()
    drive(world, run, until="rematch")
    _profile_doc(world, pat, _at_cosine(world.os.docs[V5][uuid_]["embedding"], 0.80))
    drive(world, run, until="catchup")
    assert world.reviews() == []
