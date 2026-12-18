"""A changed voiceprint switch tells the engines to re-validate (issue #69).

``request_label_resync`` is the one place every layer's voiceprint switch change ends (instance,
organization, user), after its commit. No database: its steps are recorders sharing a journal.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from typing import cast

import pytest

from app.services.privacy import label_reindex as lr

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

pytestmark = pytest.mark.unit


class _Db:
    def __init__(self, journal: list[str], fail_commit: bool = False) -> None:
        self.journal = journal
        self.fail_commit = fail_commit

    def commit(self) -> None:
        self.journal.append("commit")
        if self.fail_commit:
            raise RuntimeError("commit failed")

    def rollback(self) -> None:
        self.journal.append("rollback")


class _Row:
    value = ""


@pytest.fixture
def journal(monkeypatch) -> list[str]:
    steps: list[str] = []
    monkeypatch.setattr(lr, "_actor_username", lambda db, actor: "actor")
    monkeypatch.setattr(lr, "_lock_pending", lambda db: _Row())
    monkeypatch.setattr(lr, "_parse", lambda raw: [])
    monkeypatch.setattr(lr, "_write_pending", lambda row, records: None)
    monkeypatch.setattr(lr, "_audit", lambda *a, **k: None)

    def dispatch() -> bool:
        steps.append("dispatch")
        return True

    def publish(**kwargs: object) -> bool:
        steps.append("scope_changed")
        return True

    monkeypatch.setattr(lr, "_dispatch_task", dispatch)
    monkeypatch.setattr(lr.voiceprint_events, "publish_scope_changed", publish)
    return steps


def _request(db: _Db) -> None:
    lr.request_label_resync(
        cast("Session", db),
        lr.ResyncScope("instance"),
        actor_user_id=1,
        switch="privacy.voiceprint_matching",
        from_value=True,
        to_value=False,
    )


def test_the_event_follows_the_commit_and_precedes_the_dispatch(journal):
    _request(_Db(journal))

    assert journal == ["commit", "scope_changed", "dispatch"]


def test_a_switch_change_that_could_not_be_recorded_publishes_nothing(journal):
    _request(_Db(journal, fail_commit=True))

    assert journal == ["commit", "rollback"]
