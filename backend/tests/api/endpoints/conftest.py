"""Fixtures shared by the endpoint suites that delete accounts."""

from __future__ import annotations

import pytest


@pytest.fixture
def spy_storage_reclaim_phase(monkeypatch):
    """Neutralize the object-storage/OpenSearch reclaim phase (issue #695).

    The user-deletion tests seed rows through ``db_session`` (rolled back at the end of the
    test) but never upload real objects, so the real ``purge_account_external_copies`` would hit
    a live or unreachable MinIO for every plan entry. A SPY, not a silent stub: it asserts the
    plan is shaped like an ``AccountPurgePlan`` (every file entry carries the keys the real
    destroy depends on) before reporting a clean sweep. Request it with
    ``pytestmark = pytest.mark.usefixtures("spy_storage_reclaim_phase")``.
    """
    import app.services.accounts.account_purge as ap

    calls: list[ap.AccountPurgePlan] = []

    def _spy(plan: ap.AccountPurgePlan) -> list[dict]:
        assert isinstance(plan, ap.AccountPurgePlan)
        for file_plan in plan.files:
            assert "file_uuid" in file_plan
            assert "storage_path" in file_plan
        calls.append(plan)
        return []

    monkeypatch.setattr(ap, "purge_account_external_copies", _spy)
    return calls
