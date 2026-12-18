"""Reporting a privacy purge: its audit events and the status record the UI reads (#1280).

The purge itself is :mod:`app.services.privacy.purge`; its vocabulary is
:mod:`app.services.privacy.purge_scope`.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from typing import Any

from redis.exceptions import RedisError

from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.services.privacy.measure import GroupedCounts
from app.services.privacy.purge_scope import INFERRED_GENDER
from app.services.privacy.purge_scope import VOICEPRINTS
from app.services.privacy.purge_scope import PurgeScope
from app.services.privacy.purge_scope import TargetOutcome

logger = logging.getLogger(__name__)

#: Redis record of a purge, readable by the person who started it.
_RECORD_KEY = "privacy_purge:{task_id}"
_RECORD_TTL_SECONDS = 7 * 24 * 3600

_EVENT_FOR_TARGET = {
    VOICEPRINTS: AuditEventType.PRIVACY_VOICEPRINT_PURGE,
    INFERRED_GENDER: AuditEventType.PRIVACY_GENDER_PURGE,
}


def audit_purge(
    *,
    scope: PurgeScope,
    targets: Iterable[str],
    phase: str,
    actor_user_id: int | None,
    actor_username: str | None,
    outcome: AuditOutcome = AuditOutcome.SUCCESS,
    source_ip: str | None = None,
    user_agent: str | None = None,
    task_id: str | None = None,
    outcomes: dict[str, TargetOutcome] | None = None,
    reason: str | None = None,
    purge_reason: str | None = None,
) -> None:
    """One audit event per target, org-stamped, so an administrator can verify a purge from it.

    ``details`` hold the task id, phase, the purge's targets, the ``purge_scope`` (kind and ids;
    a ``files`` scope gives a ``file_count``), ``purge_reason`` when one was given (``retention``),
    and, for a pass that ran, that target's exact counts per store plus the residual it measured
    and whether it was all zero. ``reason`` is the OUTCOME's reason (``residual``, ``error``...),
    a different thing. Counts and ids of the scope only; never a name.
    """
    wanted = list(dict.fromkeys(targets))
    for target in wanted:
        details: dict[str, Any] = {
            "task_id": task_id,
            "phase": phase,
            "targets": wanted,
            # NOT "scope": content holds and the org audit export index `details.scope` as a
            # string, and OpenSearch rejects an object under a text-typed field (mapper_parsing_
            # exception). The rejected purge event fell to the fallback file and was unsearchable,
            # which the v0.6.0 rehearsal's audit check found.
            "purge_scope": scope.audit_details(),
        }
        if purge_reason is not None:
            details["purge_reason"] = purge_reason
        measured = (outcomes or {}).get(target)
        if measured is not None:
            details["counts"] = measured.counts
            details["residual"] = measured.residual.counts
            details["residual_unverified"] = sorted(set(measured.residual.unverified))
            details["residual_ok"] = measured.residual.ok
        if reason is not None:
            details["reason"] = reason
        audit_logger.log(
            event_type=_EVENT_FOR_TARGET[target],
            outcome=outcome,
            user_id=actor_user_id,
            username=actor_username,
            source_ip=source_ip,
            user_agent=user_agent,
            details=details,
            organization_id=scope.organization_id,
            target_user_id=scope.user_id if scope.user_id != actor_user_id else None,
        )


def purge_audit_event_types(targets: Iterable[str] | None) -> list[AuditEventType]:
    """The audit event type of each target, in order (what the status response points at)."""
    return [_EVENT_FOR_TARGET[t] for t in dict.fromkeys(targets or []) if t in _EVENT_FOR_TARGET]


def write_record(
    task_id: str,
    user_id: int | None,
    counts: GroupedCounts | dict[str, Any],
    *,
    targets: list[str] | None = None,
    residual: dict[str, int] | None = None,
    residual_ok: bool | None = None,
    residual_unverified: list[str] | None = None,
    reason: str | None = None,
) -> None:
    """Remember a purge's initiator, running counts and residual, for ``GET /privacy/purge/{id}``.

    ``reason`` is a neutral code for a purge that ended without running (``files_protected``).
    """
    try:
        from app.core.redis import get_request_redis

        record: dict[str, Any] = {"user_id": user_id, "counts": counts}
        if targets is not None:
            record["targets"] = list(targets)
        if residual is not None:
            record["residual"] = residual
            record["residual_ok"] = bool(residual_ok)
            record["residual_unverified"] = list(residual_unverified or [])
        if reason is not None:
            record["reason"] = reason
        get_request_redis().set(
            _RECORD_KEY.format(task_id=task_id), json.dumps(record), ex=_RECORD_TTL_SECONDS
        )
    except (RedisError, TypeError, ValueError):
        logger.warning(
            "privacy purge: could not store the status record for %s", task_id, exc_info=True
        )


def read_record(task_id: str) -> dict[str, Any] | None:
    """The record written by :func:`write_record`, or ``None`` (unknown, expired or no Redis)."""
    try:
        from app.core.redis import get_request_redis

        raw = get_request_redis().get(_RECORD_KEY.format(task_id=task_id))
        record = json.loads(raw) if raw else None
    except (RedisError, ValueError):
        logger.warning(
            "privacy purge: could not read the status record for %s", task_id, exc_info=True
        )
        return None
    return record if isinstance(record, dict) else None
