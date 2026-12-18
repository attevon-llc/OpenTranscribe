"""Blank the compose identity an image inherited, so a throwaway container is not a stack member.

``docker compose build`` stamps ``com.docker.compose.project`` / ``service`` / ``version`` on the
image it builds, and every container started from that image carries them. Everything that asks
"which containers belong to the stack" reads those labels (``stack_core.verify_isolation``,
``compose-project.sh``, the test-artifact sweep), so a test container that runs
``opentranscribe-backend:latest`` with a plain ``docker run`` is counted as the stack's
``backend`` service: the stack preflight then names it WRONG_PROJECT, and the sweep refuses it
as "not a test namespace". Docker cannot delete an inherited label, but ``--label key=`` replaces
its value with an empty one, and an empty project is "not a compose container" to every reader.

Shell twin: ``scripts/lib/compose-labels.sh`` (``cl_blank_label_args``), used by the gate image
build. The reason in full: ``scripts/lib/gate-container.sh`` (``gc_build``).

Stdlib only: loaded by path from ``backend/tests/fixtures/docker_ops.py`` and ``scripts/release``.
"""

from __future__ import annotations

import subprocess

COMPOSE_LABEL_PREFIX = 'com.docker.compose.'
_FORMAT = '{{range $k, $v := .Config.Labels}}{{printf "%s\\t%s\\n" $k $v}}{{end}}'
_INSPECT_TIMEOUT_S = 30


def compose_label_keys(image: str) -> list[str]:
    """The ``com.docker.compose.*`` label keys ``image`` carries with a non-empty value.

    Raises:
        subprocess.CalledProcessError: the image cannot be inspected (it is not present).
    """
    out = subprocess.run(
        ['docker', 'image', 'inspect', '--format', _FORMAT, image],
        check=True,
        capture_output=True,
        text=True,
        timeout=_INSPECT_TIMEOUT_S,
    ).stdout
    keys = []
    for line in out.splitlines():
        key, _, value = line.partition('\t')
        if key.startswith(COMPOSE_LABEL_PREFIX) and value:
            keys.append(key)
    return sorted(keys)


def blank_label_args(image: str) -> list[str]:
    """``['--label', 'com.docker.compose.project=', ...]``: put these before the image in a run."""
    return [arg for key in compose_label_keys(image) for arg in ('--label', f'{key}=')]
