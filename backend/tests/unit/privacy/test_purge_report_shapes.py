"""Characterisation of what a privacy purge reports: its audit events and its status record.

An administrator verifies a purge from the audit event, and ``GET /privacy/purge/{id}`` reads
the Redis record. Both shapes are pinned key by key, so splitting the purge module by concern
cannot change them. No database, no Redis: the sinks are fakes.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.services.privacy import purge
from app.services.privacy.measure import Residual


def test_audit_purge_writes_one_event_per_target_with_counts_and_residual(monkeypatch):
    sink = MagicMock()
    monkeypatch.setattr(purge, "audit_logger", sink)
    scope = purge.PurgeScope(kind="user", user_id=4, organization_id=6)
    outcome = purge.TargetOutcome(residual=Residual(counts={"speaker_docs": 0}))
    outcome.counts[purge.POSTGRES]["speakers"] = 3

    purge.audit_purge(
        scope=scope,
        targets=[purge.VOICEPRINTS, purge.INFERRED_GENDER, purge.VOICEPRINTS],
        phase="final",
        actor_user_id=2,
        actor_username="admin",
        outcome=AuditOutcome.PARTIAL,
        source_ip="10.0.0.1",
        user_agent="ua",
        task_id="t-1",
        outcomes={purge.VOICEPRINTS: outcome},
        reason="residual",
        purge_reason=purge.RETENTION,
    )

    calls = [c.kwargs for c in sink.log.call_args_list]
    assert [c["event_type"] for c in calls] == [
        AuditEventType.PRIVACY_VOICEPRINT_PURGE,
        AuditEventType.PRIVACY_GENDER_PURGE,
    ]
    common = {
        "outcome": AuditOutcome.PARTIAL,
        "user_id": 2,
        "username": "admin",
        "source_ip": "10.0.0.1",
        "user_agent": "ua",
        "organization_id": 6,
        "target_user_id": 4,
    }
    base_details = {
        "task_id": "t-1",
        "phase": "final",
        "targets": [purge.VOICEPRINTS, purge.INFERRED_GENDER],
        "purge_scope": {"kind": "user", "organization_id": 6, "user_id": 4},
        "purge_reason": "retention",
        "reason": "residual",
    }
    assert calls[0] == {
        **common,
        "event_type": AuditEventType.PRIVACY_VOICEPRINT_PURGE,
        "details": {
            **base_details,
            "counts": {"postgres": {"speakers": 3}, "opensearch": {}},
            "residual": {"speaker_docs": 0},
            "residual_unverified": [],
            "residual_ok": True,
        },
    }
    assert calls[1] == {
        **common,
        "event_type": AuditEventType.PRIVACY_GENDER_PURGE,
        "details": base_details,
    }


def test_purge_audit_event_types_keeps_order_and_drops_unknown():
    assert purge.purge_audit_event_types(
        [purge.INFERRED_GENDER, "nope", purge.VOICEPRINTS, purge.INFERRED_GENDER]
    ) == [AuditEventType.PRIVACY_GENDER_PURGE, AuditEventType.PRIVACY_VOICEPRINT_PURGE]
    assert purge.purge_audit_event_types(None) == []


def test_status_record_key_ttl_and_body(monkeypatch):
    store: dict[str, tuple[str, int]] = {}
    redis = MagicMock()
    redis.set.side_effect = lambda key, value, ex: store.__setitem__(key, (value, ex))
    redis.get.side_effect = lambda key: store[key][0] if key in store else None
    monkeypatch.setattr("app.core.redis.get_request_redis", lambda: redis)

    purge.write_record(
        "t-9",
        3,
        {"postgres": {"a": 1}},
        targets=[purge.VOICEPRINTS],
        residual={"x": 0},
        residual_ok=True,
        residual_unverified=None,
        reason="files_protected",
    )

    value, ttl = store["privacy_purge:t-9"]
    assert ttl == 7 * 24 * 3600
    assert json.loads(value) == {
        "user_id": 3,
        "counts": {"postgres": {"a": 1}},
        "targets": ["voiceprints"],
        "residual": {"x": 0},
        "residual_ok": True,
        "residual_unverified": [],
        "reason": "files_protected",
    }
    assert purge.read_record("t-9") == json.loads(value)
    assert purge.read_record("unknown") is None
