"""Require an IdP overlay (LLDAP / Keycloak) that the stack under test already runs.

``test_ldap_oidc.py`` used to start the overlays itself with a bare ``docker compose -p <project>
-f <overlay>.yml up -d``. That skips the stack's other overlays and the pre-built Keycloak image
(it exited 1 on a ``--fresh`` stack in RR13), which is exactly what the root ``CLAUDE.md`` forbids:
start, stop and recreate go through ``./opentr.sh``. The overlay's lifecycle belongs to
whoever started the stack (``./opentr.sh start dev --with-ldap-test``, ``scripts/test/run-dev-tests.sh``,
``scripts/test/run-auth-e2e.sh``); a test only checks that the IdP is there and, when it is not, fails
with the exact command that brings it up.
"""

from __future__ import annotations

import os
from collections.abc import Callable

from tests.fixtures.stack_preflight import load_stack_target

FRESH_PROJECT_PREFIX = "otfresh-"


class OverlayNotRunningError(AssertionError):
    """The IdP overlay a test needs is not listening."""


def _project() -> str:
    """The compose project under test: the exported one, else the resolved stack's."""
    explicit = os.environ.get("COMPOSE_PROJECT_NAME")
    if explicit:
        return explicit
    return str(load_stack_target().resolve().project)


def start_command(flag: str, project: str) -> str:
    """The ``./opentr.sh`` line that starts overlay ``--with-<flag>`` for ``project``'s stack."""
    fresh = (
        f" --fresh {project[len(FRESH_PROJECT_PREFIX) :]}"
        if project.startswith(FRESH_PROJECT_PREFIX)
        else ""
    )
    return f"./opentr.sh start dev{fresh} --with-{flag}"


def require_overlay(
    flag: str, *, port: int, is_open: Callable[[str, int], bool], project: str | None = None
) -> None:
    """Return when something listens on ``port``; otherwise fail naming the start command.

    Args:
        flag: The ``--with-<flag>`` name of the overlay (``ldap-test``, ``keycloak-test``).
        port: The host port the overlay publishes for this stack.
        is_open: ``(host, port) -> bool`` probe.
        project: The compose project; resolved from the environment when omitted.
    """
    if is_open("localhost", port):
        return
    command = start_command(flag, project or _project())
    raise OverlayNotRunningError(
        f"the {flag} overlay is not listening on localhost:{port}. Start it through the "
        f"stack's own script, with the overlays it already runs added to the same call: "
        f"{command} (or scripts/test/run-dev-tests.sh / scripts/test/run-auth-e2e.sh, which do it)."
    )
