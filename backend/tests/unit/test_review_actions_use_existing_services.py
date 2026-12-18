"""The review answers reach identities only through the existing identity and cleanup services.

The v0.8.0 speaker-embedding cutover design notes: each action calls the service the rest of the
product uses (``record_human_identity``, the ``assign-profile`` service, ``unlink_from_profile``,
``reconcile_speaker_impact``), and ``review_actions.py`` assigns no speaker column itself. The
HTTP suite (``tests/api/test_speaker_reviews_api.py``) proves the rows; this one proves the
route, with no database.
"""

from __future__ import annotations

import ast
from datetime import UTC
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.services.speakers.speaker_cleanup import SpeakerImpact
from app.services.voiceprint_upgrade import review_actions as ra
from app.services.voiceprint_upgrade.repository.reviews import ReviewRow
from app.services.voiceprint_upgrade.vocab import ReviewAction

pytestmark = pytest.mark.unit

SOURCE = Path(ra.__file__)


def _review(reason: str = "rematch_disagrees", confidence: float | None = 0.8) -> ReviewRow:
    return ReviewRow(
        id=7,
        uuid="00000000-0000-0000-0000-000000000007",
        run_id=None,
        reason=reason,
        confidence=confidence,
        created_at=datetime.now(UTC),
        resolved_at=None,
        resolution=None,
        speaker_id=11,
        speaker_uuid="00000000-0000-0000-0000-000000000011",
        media_file_id=13,
        media_file_uuid="00000000-0000-0000-0000-000000000013",
        owner_user_id=1,
        organization_id=None,
        current_profile_id=21,
        current_profile_uuid=None,
        candidate_profile_id=22,
        candidate_profile_uuid=None,
    )


@pytest.fixture
def calls(monkeypatch) -> dict[str, list]:
    """Every identity seam ``review_actions`` reaches, recorded; the database is a mock."""
    seen: dict[str, list] = {
        k: []
        for k in ("human", "assign", "unlink", "detach", "reconcile", "blacklist", "send", "close")
    }
    speaker = SimpleNamespace(
        id=11, profile_id=21, display_name="Alice", identity_source="voiceprint", media_file_id=13
    )

    def _assign(self, speaker_id, profile_id, confidence=None, **kw):
        seen["assign"].append((speaker_id, profile_id, kw))

    monkeypatch.setattr(ra.display, "speaker_for_review", lambda db, sid: speaker)
    monkeypatch.setattr(ra.display, "profile_organization", lambda db, pid: (True, None))
    monkeypatch.setattr(ra.permission_queries, "file_organization_id", lambda db, fid: None)
    monkeypatch.setattr(ra.speaker_lookup_queries, "clusters_promoted_to_holding", lambda *a: [])
    monkeypatch.setattr(
        ra,
        "PrivacyView",
        lambda db: SimpleNamespace(voiceprints=lambda f: SimpleNamespace(enabled=True)),
    )

    def _close(db, rid, **kw):
        seen["close"].append(kw)
        return True

    def _reconcile(db, impact):
        seen["reconcile"].append(impact)
        return []

    monkeypatch.setattr(ra.repo, "resolve_review", _close)
    monkeypatch.setattr(
        ra, "record_human_identity", lambda sp, **kw: seen["human"].append(kw["origin"])
    )
    monkeypatch.setattr(ra.SpeakerMatchingService, "assign_speaker_to_profile", _assign)
    monkeypatch.setattr(
        ra, "unlink_from_profile", lambda db, sps, pid, tracker, **kw: seen["unlink"].append(pid)
    )
    monkeypatch.setattr(ra, "detach_from_cluster", lambda *a, **kw: seen["detach"].append(a))
    monkeypatch.setattr(
        ra, "record_unassignment", lambda db, ids, **kw: seen["blacklist"].append(kw["profile_id"])
    )
    monkeypatch.setattr(ra, "speaker_blocked_from_profile", lambda *a: False)
    monkeypatch.setattr(ra, "profile_move_impact", lambda *a, **kw: SpeakerImpact())
    monkeypatch.setattr(ra, "capture_speaker_impact", lambda *a, **kw: SpeakerImpact())
    monkeypatch.setattr(ra, "reconcile_speaker_impact", _reconcile)
    monkeypatch.setattr(
        ra.celery_app, "send_task", lambda name, **kw: seen["send"].append((name, kw["args"]))
    )
    monkeypatch.setattr(ra.SpeakerRenameTracker, "flush", lambda self, db: 0)
    return seen


def test_keep_confirms_through_record_human_identity_and_refuses_the_candidate(calls):
    ra.resolve(MagicMock(), _review(), ReviewAction.KEEP, user_id=1)
    assert calls["human"] == ["voiceprint_upgrade_review"]
    assert calls["blacklist"] == [22]
    assert calls["assign"] == calls["unlink"] == calls["reconcile"] == []
    assert [c["resolution"] for c in calls["close"]] == ["kept"]


def test_accept_goes_through_the_assign_profile_service_honouring_the_blacklist(calls):
    ra.resolve(MagicMock(), _review(), ReviewAction.ACCEPT, user_id=1)
    assert calls["assign"] == [
        (
            11,
            22,
            {"user_id": 1, "origin": "voiceprint_upgrade_review", "override_unassignment": False},
        )
    ]
    assert len(calls["reconcile"]) == 1
    assert calls["human"] == [] and calls["unlink"] == []


def test_unlink_goes_through_unlink_from_profile_and_the_blacklist_then_reconciles(calls):
    ra.resolve(MagicMock(), _review(), ReviewAction.UNLINK, user_id=1)
    assert calls["unlink"] == [21] and calls["blacklist"] == [21]
    assert len(calls["reconcile"]) == 1
    assert calls["assign"] == [] and calls["human"] == []


def test_reembed_only_queues_the_task_by_name(calls):
    ra.resolve(MagicMock(), _review("low_quality", 0.2), ReviewAction.REEMBED, user_id=1)
    assert calls["send"] == [
        ("voiceprint_upgrade.reembed_speaker", [_review().speaker_uuid, _review().uuid])
    ]
    assert calls["close"] == [] and calls["human"] == [] and calls["reconcile"] == []


def test_review_actions_assigns_no_speaker_column_itself():
    tree = ast.parse(SOURCE.read_text())
    writes = [
        f"{node.lineno}: {ast.unparse(target)}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign | ast.AugAssign | ast.AnnAssign)
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        if isinstance(target, ast.Attribute)
    ]
    assert writes == [], f"review_actions.py writes attributes directly: {writes}"
    setattrs = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "setattr"
    ]
    assert setattrs == []
