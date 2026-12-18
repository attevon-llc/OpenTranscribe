"""The copier a tenant move hands to the catch-up serves ONE tenant (#978 SM-C).

The dirty set and the verify's mismatches name files of every tenant, and the target index is
shared with the tenant's neighbours, so what the copier does with a file that is not the tenant's
decides whether a move can destroy another organization's search results.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services.search.chunk_index_topology import ChunkIndexTarget
from app.services.search.tenant_move_queries import FileStanding
from app.tasks.search import tenant_move_task
from tests.unit.support._tenant_move_world import MPNET
from tests.unit.support._tenant_move_world import ORG
from tests.unit.support._tenant_move_world import OTHER_ORG

pytestmark = pytest.mark.unit

TARGET = ChunkIndexTarget("t-index", MPNET, None, "mpnet", "mpnet-key")


@pytest.fixture
def seams(monkeypatch: pytest.MonkeyPatch):
    deleted: list[str] = []
    indexed: list[str] = []
    standing: dict[str, FileStanding] = {}

    class _Service:
        def __init__(self, target_index) -> None:
            assert target_index is TARGET, "the copy must name the move's own target index"

        def delete_transcript_chunks(self, file_uuid: str) -> None:
            deleted.append(file_uuid)

    monkeypatch.setattr(
        tenant_move_task.db,
        "file_standing",
        lambda uuids: {u: standing[u] for u in uuids if u in standing},
    )
    monkeypatch.setattr("app.services.search.indexing_service.TranscriptIndexingService", _Service)
    monkeypatch.setattr(
        tenant_move_task,
        "_load_by_ids",
        lambda ids: [(f"u{i}", {"id": i}) for i in ids],
    )
    monkeypatch.setattr(
        tenant_move_task,
        "_index_metadata",
        lambda target, file_uuid, metadata: indexed.append(file_uuid),
    )
    return SimpleNamespace(deleted=deleted, indexed=indexed, standing=standing)


def test_the_tenants_completed_files_are_copied(seams):
    seams.standing["u1"] = FileStanding(1, True, ORG)

    gone = tenant_move_task.copy_tenant_files(ORG)(TARGET, ["u1"])

    assert (seams.indexed, seams.deleted, gone) == (["u1"], [], set())


def test_a_file_postgres_no_longer_holds_is_deleted_from_the_target_and_reported_gone(seams):
    gone = tenant_move_task.copy_tenant_files(ORG)(TARGET, ["u9"])

    assert (seams.indexed, seams.deleted, gone) == ([], ["u9"], {"u9"})


def test_the_tenants_uncompleted_file_is_deleted_from_the_target(seams):
    seams.standing["u2"] = FileStanding(2, False, ORG)

    gone = tenant_move_task.copy_tenant_files(ORG)(TARGET, ["u2"])

    assert (seams.deleted, gone) == (["u2"], {"u2"})


def test_another_tenants_file_is_neither_copied_nor_deleted(seams):
    seams.standing["u3"] = FileStanding(3, True, OTHER_ORG)
    seams.standing["u4"] = FileStanding(4, False, OTHER_ORG)

    gone = tenant_move_task.copy_tenant_files(ORG)(TARGET, ["u3", "u4"])

    assert seams.indexed == [] and seams.deleted == [], "the neighbour's documents are not ours"
    assert gone == {"u3", "u4"}, "reported gone so verification does not wait on them"


def test_the_personal_scope_copies_files_without_an_organization(seams):
    seams.standing["u5"] = FileStanding(5, True, None)
    seams.standing["u6"] = FileStanding(6, True, ORG)

    gone = tenant_move_task.copy_tenant_files(None)(TARGET, ["u5", "u6"])

    assert (seams.indexed, gone) == (["u5"], {"u6"})
