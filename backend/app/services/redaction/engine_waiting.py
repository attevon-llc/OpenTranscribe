"""A redaction scan that cannot finish because an engine role is not serving right now."""

from __future__ import annotations

from app.services.engine_roles.unavailable import RoleUnavailable


class RedactionEngineWaitingError(Exception):
    """The scan stopped on a transient engine failure and was left ``pending``.

    Not a verdict on the transcript: the task retries on the engine-role backoff, then parks
    as ``waiting`` and ``system.health_check`` re-drives it once the role is ready
    (``services/engine_roles/CLAUDE.md``). A permanent failure never raises this; it keeps
    marking the file ``failed``.

    Attributes:
        unavailable: The role that could not serve, why, and its ``Retry-After``.
    """

    def __init__(self, unavailable: RoleUnavailable) -> None:
        """Keep the unavailability the caller waits on."""
        super().__init__(f"engine role {unavailable.role.value} is not serving")
        self.unavailable = unavailable
