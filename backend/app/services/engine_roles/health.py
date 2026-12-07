"""Per-role health of the engine, read from its ``/healthz`` JSON.

The contract read here (engine lane A3, ``v080/a3-engine-memory-and-smoke``): ``/healthz``
carries a ``roles`` object keyed by the role's feature name (``"text.embed"``; the short
``"embed"`` is accepted too), each value either a state string or an object
``{"state": "ready" | "loading" | "evicted" | "failed" | ..., "ready": bool, "reason": str}``.
A role is ready when ``ready`` is true or, without it, when ``state == "ready"``.

An engine that predates ``roles`` still answers: a role is ready when the engine is ``ready``
and advertises the role's feature in ``features``, which is all such an engine can say. No body
at all (engine down, not deployed) is ``unreachable`` for every role.

The body comes from ``diar_sidecar_status.sidecar_status``, the TTL-cached ``/healthz`` read
every engine probe shares (bounded 5 s timeout, ~8 s cache), so asking for every role costs at
most one request.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.services.engine_roles.roles import EngineRole
from app.services.engine_roles.roles import role_from_wire

#: Most characters of an engine-supplied reason kept for the admin page (operators only).
_DETAIL_MAX = 200


@dataclass(frozen=True)
class RoleHealth:
    """One role's health.

    Attributes:
        role: The role.
        ready: Whether it can serve now.
        state: The engine's word for it, or ``unreachable`` / ``not_served`` / ``not_ready``.
        detail: The engine's reason, when it gave one (admin display only, truncated).
    """

    role: EngineRole
    ready: bool
    state: str
    detail: str | None = None


def _entry(role: EngineRole, value: Any) -> RoleHealth:
    if isinstance(value, str):
        return RoleHealth(role, value == "ready", value)
    if not isinstance(value, dict):
        return RoleHealth(role, False, "unknown")
    state = str(value.get("state") or "")
    ready_field = value.get("ready")
    ready = ready_field if isinstance(ready_field, bool) else state == "ready"
    reason = value.get("reason") or value.get("detail")
    detail = str(reason)[:_DETAIL_MAX] if reason else None
    return RoleHealth(role, ready, state or ("ready" if ready else "not_ready"), detail)


def parse_role_health(body: dict[str, Any]) -> dict[EngineRole, RoleHealth]:
    """Every role's health from one ``/healthz`` body (``{}`` = the engine did not answer)."""
    if not body:
        return {role: RoleHealth(role, False, "unreachable") for role in EngineRole}
    engine_ready = body.get("state") == "ready"
    features = {str(f) for f in body.get("features") or ()}
    result: dict[EngineRole, RoleHealth] = {}
    for role in EngineRole:
        if role.value in features:
            state = "ready" if engine_ready else str(body.get("state") or "not_ready")
            result[role] = RoleHealth(role, engine_ready, state)
        else:
            result[role] = RoleHealth(role, False, "not_served")
    roles = body.get("roles")
    if isinstance(roles, dict):
        for key, value in roles.items():
            named = role_from_wire(str(key))
            if named is not None:
                result[named] = _entry(named, value)
    return result


def engine_role_health(base_url: str | None = None) -> dict[EngineRole, RoleHealth]:
    """Every role's health as the engine reports it now (cached ``/healthz``)."""
    from app.transcription.diar_sidecar_status import sidecar_status

    return parse_role_health(sidecar_status(base_url))


def role_ready(role: EngineRole) -> bool:
    """Whether the engine reports ``role`` ready."""
    return engine_role_health()[role].ready
