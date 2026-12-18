"""The deletion-residue seed populates everything that depends on a live session.

``integration/test_deletion_residue_live.py`` refuses to run when a table that depends on
``media_file`` (through any chain of foreign keys) has no seeded row, because the delete of that
table would then go untested. ``live_session_checkpoint`` hangs off ``live_session``. Run with
``scripts/test/run-backend-tests.sh --throwaway-db``.
"""

from __future__ import annotations

import pytest

from app.services.live import session_queries as q
from tests.integration.deletion_residue import media_file_closure
from tests.integration.deletion_seed import seed_live_session

pytestmark = pytest.mark.unit


def test_every_table_depending_on_a_live_session_gets_a_seeded_row(db_session, normal_user):
    media = q.create_live_file(db_session, user_id=normal_user.id, organization_id=None, title="t")
    db_session.flush()

    seed_live_session(db_session, int(media.id), int(normal_user.id))
    _reached, edge_rows = media_file_closure(db_session.connection(), [int(media.id)])

    unpopulated = sorted(
        f"{e.child}.{e.child_col}"
        for e, rows in edge_rows.items()
        if e.parent == "live_session" and rows == 0
    )
    assert not unpopulated, unpopulated
    assert any(e.child == "live_session_checkpoint" for e in edge_rows), edge_rows
