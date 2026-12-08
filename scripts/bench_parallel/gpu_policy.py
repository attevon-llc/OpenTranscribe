"""The cards a tool must never touch, read from ``OT_FORBIDDEN_GPUS`` (default ``0``).

One reader for every Python tool that picks a GPU, so a host with a different rule changes one
environment variable and no code. Indices are ``nvidia-smi``'s.
"""

from __future__ import annotations

from collections.abc import Mapping

ENV_VAR = 'OT_FORBIDDEN_GPUS'


def forbidden_gpus_from_env(environ: Mapping[str, str]) -> frozenset[int]:
    """GPU indices no tool may use (the default is the card reserved for unrelated work)."""
    return frozenset(int(x) for x in environ.get(ENV_VAR, '0').split(',') if x.strip())
