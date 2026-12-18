"""``get_media_file`` is one primary-key probe of ``media_file``, on a library-sized world.

Natural mode over ``plan_worlds.LIBRARY_SEED`` (statistics included), as the request role: on an
empty, unanalysed table the planner has no reason to prefer the primary key over any other index
that carries ``id``, so only a real library makes the choice meaningful. Needs Postgres.
"""

from __future__ import annotations

import pytest
from app_plan import render
from app_plan import scanned
from library_plan import plan_of
from library_plan import reads_one_of
from plan_worlds import LIBRARY_SEED
from plan_worlds import indexes_led_by

from app.services.notifications.file_notification_queries import get_media_file

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED


def test_the_notification_file_lookup_reads_the_primary_key(seed_session, seed_handle):
    db, h = seed_session, seed_handle

    assert get_media_file(db, h["org_file_a"]) is not None
    plan = plan_of(db, lambda: get_media_file(db, h["org_file_a"]))

    reads_one_of(plan, indexes_led_by(db, "media_file", "id"))
    assert scanned(plan) <= 1, render(plan)
