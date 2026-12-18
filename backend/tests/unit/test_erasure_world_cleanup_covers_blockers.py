"""The erasure-receipt world's cleanup removes every row that blocks deleting its users.

``cleanup`` deletes the world's users in ONE transaction and swallows a failure, so a table that
references ``user`` without ``ON DELETE CASCADE`` / ``SET NULL`` and is not deleted first rolled the
whole cleanup back, silently. The privacy retention tests leave a speaker profile behind (no
erasure runs to remove it): the subject, its recordings and a legal-hold file then outlived the
run and showed in the admin gallery with their objects already gone (404 thumbnails in e2e).
"""

from __future__ import annotations

import re

import pytest

from app.models.chat import ChatConversation
from app.models.comment import Comment
from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile
from tests.integration import erasure_receipt_world as world_module

# What ``build_world`` creates for the subject and the other user.
_WORLD_MODELS = (MediaFile, Comment, ChatConversation, SpeakerProfile, Speaker)
_SAFE = {"CASCADE", "SET NULL"}


class _Recorder:
    def __init__(self) -> None:
        self.statements: list[str] = []

    def execute(self, clause, params=None):
        self.statements.append(str(clause))

    def commit(self) -> None: ...

    def rollback(self) -> None: ...

    def close(self) -> None: ...


@pytest.fixture
def deleted_tables(monkeypatch) -> set[str]:
    recorder = _Recorder()
    monkeypatch.setattr(world_module, "_db", lambda: recorder)
    monkeypatch.setattr("app.services.opensearch_service.get_opensearch_client", lambda: None)
    world_module.cleanup(world_module.World(user_id=1, email="x", org_id=None, other_user_id=2))
    found = set()
    for stmt in recorder.statements:
        match = re.match(r'\s*DELETE FROM "?(\w+)"?', stmt)
        if match:
            found.add(match.group(1))
    return found


def _user_fks(model):
    for column in model.__table__.columns:
        for fk in column.foreign_keys:
            if fk.constraint.referred_table.name == "user":
                yield column, fk


def _cascades_from_deleted(model, deleted: set[str]) -> bool:
    return any(
        fk.ondelete == "CASCADE" and fk.constraint.referred_table.name in deleted
        for column in model.__table__.columns
        for fk in column.foreign_keys
    )


def test_cleanup_deletes_every_world_row_that_blocks_a_user_delete(deleted_tables):
    blockers = []
    for model in _WORLD_MODELS:
        table = model.__tablename__
        unsafe = [c.name for c, fk in _user_fks(model) if (fk.ondelete or "") not in _SAFE]
        if (
            unsafe
            and table not in deleted_tables
            and not _cascades_from_deleted(model, deleted_tables)
        ):
            blockers.append(f"{table}({', '.join(unsafe)})")
    assert blockers == [], f"cleanup would roll back on a user FK from: {blockers}"
