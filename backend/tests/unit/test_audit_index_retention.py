"""OpenSearch audit index retention: strict names, the floor, never a wildcard (issue #1132, R4)."""

from __future__ import annotations

from collections.abc import Collection
from datetime import UTC
from datetime import datetime
from typing import Any

import pytest
from opensearchpy.exceptions import TransportError

from app.core.constants.audit import AUDIT_RETENTION_FLOOR_DAYS
from app.services.audit import audit_index_retention as air

NOW = datetime(2026, 12, 9, tzinfo=UTC)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("audit-logs-2025.01", (2025, 1)),
        ("audit-logs-2024.12", (2024, 12)),
    ],
)
def test_a_monthly_name_parses(name, expected):
    first = air.first_day_of(name)
    assert first is not None and (first.year, first.month, first.day) == (*expected, 1)


@pytest.mark.parametrize(
    "name",
    [
        "audit-logs-*",
        "audit-logs-2025.13",
        "audit-logs-2025.00",
        "audit-logs-2025.1",
        "audit-logs-2025.01-backup",
        "x-audit-logs-2025.01",
        "audit-logs-2025.01\n",
        "audit-logs-",
        "transcripts",
        "",
    ],
)
def test_anything_else_is_not_an_audit_index(name):
    assert air.first_day_of(name) is None
    assert air.expired_index_names([name], 365, NOW) == []


def test_december_ends_on_the_first_of_january():
    december = air.first_day_of("audit-logs-2025.12")
    assert december is not None
    assert air.month_end(december).isoformat() == "2026-01-01"


def test_a_month_goes_only_after_it_ended_more_than_the_retention_ago():
    names = ["audit-logs-2025.12", "audit-logs-2025.11", "audit-logs-2025.10", "audit-logs-2026.12"]
    # 400 days before 2026-12-09 is 2025-11-04: only a month that ended on or before it expires,
    # so November 2025 (ended 2025-12-01) is kept and October 2025 (ended 2025-11-01) goes.
    assert air.expired_index_names(names, 400, NOW) == ["audit-logs-2025.10"]


def test_a_month_is_judged_by_its_end_not_its_first_day():
    """December 2025 began 343 days ago but ended 342 days ago: its newest events are in range."""
    assert air.expired_index_names(["audit-logs-2025.12"], 365, NOW) == []
    # November 2025 ended 2025-12-01, 373 days ago: out of range.
    assert air.expired_index_names(["audit-logs-2025.11"], 365, NOW) == ["audit-logs-2025.11"]


def test_the_floor_is_enforced_here_whatever_the_caller_passes():
    names = ["audit-logs-2026.06", "audit-logs-2025.10", "audit-logs-2024.01"]
    assert air.expired_index_names(names, 30, NOW) == air.expired_index_names(
        names, AUDIT_RETENTION_FLOOR_DAYS, NOW
    )
    assert "audit-logs-2026.06" not in air.expired_index_names(names, 1, NOW)


@pytest.mark.parametrize("keep", [0, -1])
def test_zero_keeps_everything(keep):
    assert air.expired_index_names(["audit-logs-2001.01"], keep, NOW) == []


class FakeIndices:
    def __init__(self, deleted: list[Any], fail: Collection[str] = ()):
        self.deleted, self.fail = deleted, set(fail)

    def delete(self, **kwargs: Any) -> None:
        self.deleted.append(kwargs)
        if kwargs["index"] in self.fail:
            raise TransportError(403, "cluster says no")


class FakeCat:
    def __init__(self, names: list[str], error: Exception | None = None):
        self.names, self.error = names, error
        self.asked: list[Any] = []

    def indices(self, **kwargs: Any) -> list[dict[str, str]]:
        self.asked.append(kwargs)
        if self.error:
            raise self.error
        return [{"index": n} for n in self.names]


class FakeClient:
    def __init__(self, names, fail=(), error=None):
        self.calls: list[Any] = []
        self.cat = FakeCat(names, error)
        self.indices = FakeIndices(self.calls, fail)


OLD = ["audit-logs-2023.01", "audit-logs-2023.02"]
KEEP = ["audit-logs-2026.11", "audit-logs-2026.12", ".kibana", "transcripts"]


def test_every_delete_names_one_concrete_index_never_a_pattern():
    client = FakeClient(OLD + KEEP)
    result = air.prune_audit_indices(client, 365, NOW)

    assert result.deleted == OLD and result.failed == []
    assert [c["index"] for c in client.calls] == OLD
    assert all("*" not in c["index"] and "," not in c["index"] for c in client.calls)
    # The only wildcard anywhere is the read that lists.
    assert client.cat.asked == [{"index": "audit-logs-*", "format": "json", "h": "index"}]


def test_a_failed_delete_is_reported_and_the_rest_still_go():
    client = FakeClient(OLD, fail={"audit-logs-2023.01"})
    result = air.prune_audit_indices(client, 365, NOW)
    assert result.failed == ["audit-logs-2023.01"]
    assert result.deleted == ["audit-logs-2023.02"]


def test_an_unreachable_cluster_deletes_nothing_and_raises_nothing():
    client = FakeClient(OLD, error=ConnectionError("down"))
    result = air.prune_audit_indices(client, 365, NOW)
    assert result.deleted == [] and result.error == "ConnectionError"
    assert client.calls == []


def test_retention_off_does_not_even_list():
    client = FakeClient(OLD)
    assert air.prune_audit_indices(client, 0, NOW).deleted == []
    assert client.cat.asked == [] and client.calls == []
