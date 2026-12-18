"""The speaker-profile access log: gated, deduplicated, org-stamped, name-free (issue #1132, R10).

``record_content_event`` is the real code under test; only its three outside dependencies (the
settings read, the Redis claim and the sink) are replaced.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from app.auth.audit_events import AuditEventType
from app.services.audit import content_audit
from app.services.audit.content_audit import GATED_EVENTS
from app.services.privacy import profile_access_log

DB: Any = None
ACTOR: Any = SimpleNamespace(id=7, uuid=uuid.uuid4(), email="actor@example.test")


def _profile(owner_id: int = 8, organization_id: int | None = 3) -> Any:
    return SimpleNamespace(
        uuid=uuid.uuid4(), user_id=owner_id, organization_id=organization_id, name="Private Name"
    )


@pytest.fixture
def sink(monkeypatch):
    """Capture ``audit_logger.log`` keyword arguments; auditing on, no dedup claim yet."""
    events: list[dict[str, Any]] = []
    state: dict[str, Any] = {"enabled": True, "seen": set()}
    monkeypatch.setattr(content_audit.audit_logger, "log", lambda **kw: events.append(kw))
    monkeypatch.setattr(
        content_audit, "content_audit_enabled", lambda db, request=None: state["enabled"]
    )

    def already(event, actor_id, resource_uuid, surface):
        key = (event, actor_id, resource_uuid, surface)
        hit = key in state["seen"]
        state["seen"].add(key)
        return hit

    monkeypatch.setattr(content_audit, "_already_recorded", already)
    return SimpleNamespace(events=events, state=state)


def test_the_view_event_is_opt_in_and_delete_is_not(sink):
    assert AuditEventType.CONTENT_SPEAKER_PROFILE_VIEW in GATED_EVENTS
    assert AuditEventType.SPEAKER_PROFILE_DELETE not in GATED_EVENTS


def test_nothing_is_recorded_while_content_auditing_is_off(sink):
    sink.state["enabled"] = False
    written = profile_access_log.record_profile_view(
        DB, None, actor=ACTOR, profile=_profile(), surface="occurrences"
    )
    assert written is False and sink.events == []


def test_a_view_is_stamped_from_the_profile_and_carries_no_name(sink):
    profile = _profile(owner_id=8, organization_id=3)
    assert profile_access_log.record_profile_view(
        DB, None, actor=ACTOR, profile=profile, surface="occurrences"
    )
    (event,) = sink.events
    assert event["event_type"] is AuditEventType.CONTENT_SPEAKER_PROFILE_VIEW
    assert event["organization_id"] == 3
    assert event["tenant_scope"] == "org"
    assert event["target_user_id"] == 8  # "who looked at Alice's profile" is one filter
    assert event["user_id"] == ACTOR.id
    assert (event["resource_type"], event["resource_uuid"]) == (
        "speaker_profile",
        str(profile.uuid),
    )
    assert event["details"] == {"surface": "occurrences"}
    assert "Private Name" not in repr(event)


def test_a_personal_profile_is_not_org_scoped(sink):
    profile_access_log.record_profile_view(
        DB, None, actor=ACTOR, profile=_profile(organization_id=None), surface="occurrences"
    )
    assert sink.events[0]["tenant_scope"] == "personal"
    assert sink.events[0]["organization_id"] is None


def test_a_repeat_view_inside_the_window_is_one_event(sink):
    profile = _profile()
    for _ in range(3):
        profile_access_log.record_profile_view(
            DB, None, actor=ACTOR, profile=profile, surface="occurrences"
        )
    assert len(sink.events) == 1
    # A different surface of the same profile is a different view.
    profile_access_log.record_profile_view(DB, None, actor=ACTOR, profile=profile, surface="other")
    assert len(sink.events) == 2


def test_a_list_is_one_event_with_an_exact_count_and_at_most_100_uuids(sink):
    uuids = [str(uuid.uuid4()) for _ in range(250)]
    assert profile_access_log.record_profile_list_view(
        DB, None, actor=ACTOR, organization_id=3, profile_uuids=uuids
    )
    (event,) = sink.events
    assert event["details"]["count"] == 250
    assert event["details"]["profile_uuids"] == uuids[:100]
    assert event["details"]["surface"] == "list"
    assert event["organization_id"] == 3
    assert event["target_user_id"] is None


def test_a_sink_failure_never_reaches_the_request(sink, monkeypatch):
    def boom(**kwargs):
        raise RuntimeError("sink down")

    monkeypatch.setattr(content_audit.audit_logger, "log", boom)
    assert (
        profile_access_log.record_profile_view(
            DB, None, actor=ACTOR, profile=_profile(), surface="occurrences"
        )
        is False
    )
