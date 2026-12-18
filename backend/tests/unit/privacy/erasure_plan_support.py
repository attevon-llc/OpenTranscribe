"""Shared assertions of the erasure repository plan tests (one case per public function)."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from collections.abc import Iterable
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from types import ModuleType
from typing import Any

from app.models.erasure import ErasureLedgerEntry
from app.models.organization import Organization
from app.models.user import User
from app.services.privacy import erasure_ledger_service as ledger

_WRITES = ("INSERT", "SAVEPOINT", "RELEASE", "ROLLBACK")


def public_functions(module: ModuleType, *, not_sql: Iterable[str] = ()) -> set[str]:
    """The names a plan test must cover: the module's own public functions, bar ``not_sql`` (those
    that only build a clause and issue nothing)."""
    skip = set(not_sql)
    return {
        name
        for name, fn in inspect.getmembers(module, inspect.isfunction)
        if not name.startswith("_") and fn.__module__ == module.__name__ and name not in skip
    }


def assert_no_seq_scans(
    plans: ModuleType, db: Any, call: Callable[[], object], tables: Iterable[str]
) -> None:
    """Every statement ``call`` issued reads ``tables`` through an index (seq scans forced off).

    ``plans`` is the ``app_plan`` module, imported by the test file itself: the plan-coverage guard
    only counts files that import it.
    """
    statements = plans.capture(db, call)
    assert statements, "the call issued no statement"
    names = tuple(tables)
    for statement in statements:
        if statement.statement.lstrip().upper().startswith(_WRITES):
            continue
        plans.assert_no_seq_scan(plans.app_explain(db, statement, forced=True), names)


def grace_entry(db: Any, user: User, org: Organization) -> ErasureLedgerEntry:
    """A scheduled (grace-period) ``org_member`` erasure of ``user`` in ``org``, due tomorrow.

    The ledger journals every entry under ``DATA_DIR``: the caller points it at a temp dir.
    """
    entry = ledger.record_request(
        db,
        subject_type="org_member",
        subject_user_id=user.id,
        subject_user_uuid=user.uuid,
        subject_organization_id=org.id,
        subject_organization_uuid=org.uuid,
        actor_kind="org_admin",
        status="deferred",
        deferred_reason="grace_period",
        scheduled_for=datetime.now(UTC) + timedelta(days=1),
    )
    assert entry is not None
    return entry
