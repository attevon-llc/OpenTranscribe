"""Unassign acts only on the cluster's members (no database).

``unassign_speakers`` loads the listed speakers by owner and tenant; the members-only rule then
keeps a speaker only when a membership row or its ``cluster_id`` puts it in THIS cluster. A
speaker merely linked to the cluster's profile (direct assign), or in another cluster, used to
be unlinked from the profile, renamed, blacklisted and cannot-linked against every member. The
route-level check is ``api/test_speaker_unassign_blacklist_routes.py``
(``test_unassign_refuses_a_speaker_that_is_not_in_the_cluster``).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import cast

import pytest

from app.models.speaker import Speaker
from app.services.clustering.cluster_identity import cluster_members_only

pytestmark = pytest.mark.unit


def _sp(sid: int, cluster_id: int | None) -> Speaker:
    return cast(Speaker, SimpleNamespace(id=sid, cluster_id=cluster_id))


def test_only_members_by_row_or_cluster_id_are_kept() -> None:
    by_row = _sp(1, None)  # membership row, cluster_id not set
    by_column = _sp(2, 10)  # cluster_id set, no row
    elsewhere = _sp(3, 11)  # another cluster
    profile_only = _sp(4, None)  # linked to the profile, in no cluster

    kept = cluster_members_only(10, [by_row, by_column, elsewhere, profile_only], {1})

    assert [s.id for s in kept] == [1, 2]


def test_no_member_listed_keeps_nobody() -> None:
    assert cluster_members_only(10, [_sp(3, 11), _sp(4, None)], set()) == []
