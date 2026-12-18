"""One sweep reads the pending assemblies in one statement, however many files have parts. Needs Postgres."""

from __future__ import annotations

import contextlib
import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime

import pytest
from app_plan import capture

from app.services.live import assembly_redispatch as rd

pytestmark = pytest.mark.unit


def test_a_thousand_files_with_parts_are_asked_in_one_statement(db_session):
    listed = {uuid_pkg.uuid4() for _ in range(1200)}

    @contextlib.contextmanager
    def factory():
        yield db_session

    statements = capture(
        db_session,
        lambda: rd.sweep(
            factory, lambda _s: "task", now=datetime.now(UTC), list_parts=lambda: listed
        ),
    )

    assert len([s for s in statements if "live_session" in s.statement]) == 1
