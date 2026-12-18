"""The ``live/`` orphan sweep's decisions (issue #69): what is removed, what is kept, the bounds.

No storage and no database: the listing, the two queries and the discard are recorders, so what
is asserted is which file's archive is discarded. The queries themselves run against Postgres in
``test_live_sweeper.py`` (``scripts/test/run-backend-tests.sh --throwaway-db``).
"""

from __future__ import annotations

import contextlib
import uuid as uuid_pkg

import pytest

from app.services.live import archive_orphans as ao

pytestmark = pytest.mark.unit

A, B, C = (uuid_pkg.UUID(int=n) for n in (1, 2, 3))


@contextlib.contextmanager
def _db():
    yield object()


class _Rig:
    def __init__(
        self,
        monkeypatch,
        *,
        kept: set[uuid_pkg.UUID],
        kept_parts: set[uuid_pkg.UUID] | None = None,
        any_file: bool = True,
    ) -> None:
        self.discarded: list[str] = []
        self.discarded_parts: list[str] = []
        self.asked: list[list[uuid_pkg.UUID]] = []
        kept_parts = kept if kept_parts is None else kept_parts

        def kept_of(_db, uuids):
            self.asked.append(list(uuids))
            return kept & set(uuids)

        monkeypatch.setattr(ao.sq, "any_media_file", lambda _db: any_file)
        monkeypatch.setattr(ao.sq, "kept_archive_file_uuids", kept_of)
        monkeypatch.setattr(
            ao.sq, "kept_parts_file_uuids", lambda _db, uuids: kept_parts & set(uuids)
        )

    def sweep(self, listed, parts=(), **kw) -> ao.OrphanReport:
        return ao.sweep(
            _db,
            list_uuids=lambda: ao.Listed(set(listed), set(parts)),
            discard_assembled=self.discarded.append,
            discard_parts=self.discarded_parts.append,
            **kw,
        )


def test_a_prefix_no_session_or_file_keeps_is_discarded_and_a_kept_one_is_not(
    monkeypatch,
) -> None:
    rig = _Rig(monkeypatch, kept={B})
    report = rig.sweep({A, B, C})
    assert rig.discarded == [str(A), str(C)]
    assert (report.examined, report.removed, report.refused) == (3, 2, False)


def test_each_root_is_judged_by_its_own_rule(monkeypatch) -> None:
    """A recording that is attached keeps ``live/``, but its left-over parts are removed."""
    rig = _Rig(monkeypatch, kept={A}, kept_parts=set())
    report = rig.sweep({A}, parts={A, B})
    assert rig.discarded == []
    assert rig.discarded_parts == [str(A), str(B)]
    assert (report.examined, report.removed) == (3, 2)


def test_parts_of_a_session_waiting_for_assembly_are_kept(monkeypatch) -> None:
    rig = _Rig(monkeypatch, kept={A}, kept_parts={A})
    rig.sweep({A}, parts={A})
    assert rig.discarded == [] and rig.discarded_parts == []


def test_an_empty_database_refuses_instead_of_discarding_every_archive(monkeypatch) -> None:
    rig = _Rig(monkeypatch, kept=set(), any_file=False)
    report = rig.sweep({A, B}, parts={C})
    assert report.refused
    assert rig.discarded == [] and rig.discarded_parts == []


def test_a_tick_removes_at_most_its_bound_across_both_roots_and_asks_in_batches(
    monkeypatch,
) -> None:
    rig = _Rig(monkeypatch, kept=set())
    report = rig.sweep({A, B, C}, parts={A}, batch=2, max_removals=3)
    assert report.removed == 3
    assert rig.discarded == [str(A), str(B), str(C)]
    assert rig.discarded_parts == []  # the bound was spent on the first root
    assert [len(chunk) for chunk in rig.asked] == [2, 1]


def test_nothing_listed_asks_nothing(monkeypatch) -> None:
    rig = _Rig(monkeypatch, kept=set())
    assert rig.sweep(set()) == ao.OrphanReport()
    assert rig.asked == []


@pytest.mark.parametrize(
    ("key", "want"),
    [
        (f"live/{A}/", A),
        (f"live/{A}/audio.wav", A),
        ("live/not-a-uuid/audio.wav", None),
        (f"user_1/file_2/{A}", None),
        ("live", None),
    ],
)
def test_only_a_live_uuid_prefix_names_a_file(key: str, want) -> None:
    assert ao.file_uuid_of(key) == want


def test_a_parts_key_names_its_file_only_under_its_own_root() -> None:
    assert ao.file_uuid_of(f"live-parts/{A}/000000000000.s16le", ao.PARTS_ROOT) == A
    assert ao.file_uuid_of(f"live-parts/{A}/000000000000.s16le") is None
