"""The erasure-receipt world's cleanup removes every row that blocks deleting its users.

The cleanup used to delete the world's users with its own short list of tables in ONE
transaction and swallow a failure, so a table that references ``user`` without ``ON DELETE
CASCADE`` / ``SET NULL`` and was not on the list rolled the whole cleanup back, silently (the
privacy retention tests left a speaker profile behind, and the subject, its recordings and a
legal-hold file outlived the run). It now hands each account to the app's own deletion passes
(``tests/integration/throwaway_accounts.delete_user_rows``) and raises when one is refused.

Three facts keep that true, without a database:

* the cleanup runs the passes for BOTH world accounts, and a refusal on one does not skip the
  other (the DB-backed proof that the rows really go is
  ``tests/integration/test_throwaway_account_cleanup.py``);
* a refused account fails the cleanup loudly;
* every non-cascading foreign key into ``user`` of the world's models is one the deletion passes
  are registered to handle (``test_user_deletion_fk_coverage.REGISTRY``, which that module checks
  against the live schema and the passes' source).
"""

from __future__ import annotations

import pytest

from app.models.chat import ChatConversation
from app.models.comment import Comment
from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile
from tests.integration import erasure_receipt_world as world_module
from tests.integration.deletion_residue import TeardownIncompleteError
from tests.unit.models.test_user_deletion_fk_coverage import REGISTRY

# What ``build_world`` creates for the subject and the other user.
_WORLD_MODELS = (MediaFile, Comment, ChatConversation, SpeakerProfile, Speaker)
_SAFE = {"CASCADE", "SET NULL"}
_WORLD = world_module.World(user_id=1, email="x", org_id=None, other_user_id=2)


class _Recorder:
    """A session that accepts the audit-row statements; the account passes are planted apart."""

    def execute(self, clause, params=None) -> None: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...

    def close(self) -> None: ...


@pytest.fixture
def passes_run(monkeypatch) -> list[int]:
    """The account ids the cleanup handed to the deletion passes, in order."""
    ran: list[int] = []
    monkeypatch.setattr(world_module, "_db", _Recorder)
    monkeypatch.setattr("app.services.opensearch_service.get_opensearch_client", lambda: None)
    monkeypatch.setattr(world_module, "delete_user_rows", lambda _db, user_id: ran.append(user_id))
    # The hold release reads the database (covered by integration/test_throwaway_account_cleanup).
    monkeypatch.setattr(world_module, "release_holds_of", lambda _db, _ids: None)
    return ran


def _user_fks(model):
    for column in model.__table__.columns:
        for fk in column.foreign_keys:
            if fk.constraint.referred_table.name == "user":
                yield column, fk


def test_cleanup_runs_the_deletion_passes_for_both_world_accounts(passes_run):
    world_module.cleanup(_WORLD)
    assert passes_run == [1, 2]


def test_a_refused_account_fails_the_cleanup_and_the_other_is_still_deleted(
    monkeypatch, passes_run
):
    def refuse_first(_db, user_id):
        if user_id == 1:
            raise RuntimeError("planted: the delete is refused")
        passes_run.append(user_id)

    monkeypatch.setattr(world_module, "delete_user_rows", refuse_first)
    with pytest.raises(TeardownIncompleteError, match=r"user 1: RuntimeError: planted"):
        world_module.cleanup(_WORLD)
    assert passes_run == [2], "the second account must still be deleted after the first refusal"


def test_cleanup_deletes_every_world_row_that_blocks_a_user_delete():
    blockers = []
    for model in _WORLD_MODELS:
        table = model.__tablename__
        unsafe = [c.name for c, fk in _user_fks(model) if (fk.ondelete or "") not in _SAFE]
        unregistered = [name for name in unsafe if f"{table}.{name}" not in REGISTRY]
        if unregistered:
            blockers.append(f"{table}({', '.join(unregistered)})")
    assert blockers == [], f"a user FK the deletion passes are not registered for: {blockers}"
    assert any(
        f"{m.__tablename__}.{c.name}" in REGISTRY for m in _WORLD_MODELS for c, _ in _user_fks(m)
    ), "the scan found no registered world foreign key at all"
