"""The isolation rule every subcommand that writes shares: a target proven isolated, never a declared one.

A flag names a target; it does not prove it. Inside any backend container the settings are the
compose-internal ones (``postgres:5432``, ``opensearch:9200``), so a port check alone passes there.
The proof is a token the wrapper script mints only after the stack resolver has verified that the
ports belong to the ``otfresh-<name>`` compose project (``scripts/bench/scale-data.sh``) or the throwaway
Postgres has been provisioned (``scripts/lib/throwaway-pg.sh``). This module refuses unless the
host and port the process is about to connect to equal that token, so an environment the wrapper
never saw cannot pass. There is deliberately no override flag.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from collections.abc import Mapping

from app.core.env import env_str
from app.scripts.corpus_injection import env as inj_env

LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
FRESH_PROJECT_PREFIX = "otfresh-"

# service -> (env var holding the host, env var holding the port, token env var)
_FRESH_SERVICES = {
    "postgres": ("POSTGRES_HOST", "POSTGRES_PORT", "OTLOAD_TARGET_PG"),
    "opensearch": ("OPENSEARCH_HOST", "OPENSEARCH_PORT", "OTLOAD_TARGET_OS"),
    "minio": ("MINIO_HOST", "MINIO_PORT", "OTLOAD_TARGET_MINIO"),
}


Reader = Callable[[str], str]


class NotIsolatedError(RuntimeError):
    """The target was not proven to be a throwaway or ``--fresh`` stack."""


def sanitize_fresh_name(raw: str) -> str:
    """The compose-project slug of a ``--fresh`` name; byte-equal to ``opentr.sh fresh_sanitize_name``."""
    return re.sub(r"[^a-z0-9]+", "-", (raw or "default").lower()).strip("-") or "default"


def _endpoint(get: Reader, host_var: str, port_var: str) -> str:
    return f"{get(host_var)}:{get(port_var)}"


def _prove_fresh(name: str, get: Reader) -> None:
    slug = sanitize_fresh_name(name)
    if (
        get("OTLOAD_TARGET_FRESH") != slug
        or get("OTLOAD_TARGET_PROJECT") != f"{FRESH_PROJECT_PREFIX}{slug}"
    ):
        raise NotIsolatedError(
            f"No proof that this process targets the {FRESH_PROJECT_PREFIX}{slug} stack. Run it "
            "through `./opentr.sh scale-data ... --fresh NAME`, which resolves the stack's real "
            "ports first; a bare `python -m app.scripts.scale_dataset` (or a shell inside a "
            "backend container) is refused because it would write to the stack it runs in."
        )
    for service, (host_var, port_var, token_var) in _FRESH_SERVICES.items():
        actual, proven = _endpoint(get, host_var, port_var), get(token_var)
        if not proven or actual != proven or get(host_var) not in LOOPBACK_HOSTS:
            raise NotIsolatedError(
                f"{service} would connect to {actual!r} but the {FRESH_PROJECT_PREFIX}{slug} "
                f"stack was proven at {proven or '(nothing)'!r} on a loopback host; refusing."
            )


def _prove_throwaway(get: Reader) -> None:
    actual = f"{_endpoint(get, 'POSTGRES_HOST', 'POSTGRES_PORT')}/{get('POSTGRES_DB')}"
    proven = get("OT_THROWAWAY_PG")
    if not proven or actual != proven or get("POSTGRES_HOST") not in LOOPBACK_HOSTS:
        raise NotIsolatedError(
            f"--throwaway-db needs the database `scripts/test/run-backend-tests.sh --throwaway-db` "
            f"provisioned ({proven or 'OT_THROWAWAY_PG is not set'}); this process would connect "
            f"to {actual!r}."
        )
    for host_var in ("OPENSEARCH_HOST", "MINIO_HOST"):
        if get(host_var) and get(host_var) not in LOOPBACK_HOSTS:
            raise NotIsolatedError(f"{host_var}={get(host_var)!r} is not a loopback host")


def require_isolated_target(
    fresh: str | None, throwaway: bool, env: Mapping[str, str] | None = None
) -> str:
    """Return the proven target's label, or raise unless the connection settings match the wrapper's proof."""
    if bool(fresh) == bool(throwaway):
        raise NotIsolatedError(
            "Declare the target: exactly one of --fresh NAME or --throwaway-db. "
            "Seeding a database that is not explicitly isolated is refused."
        )
    if env is None:
        inj_env.guard_live_stack(allow=False)
        get: Reader = env_str
    else:
        given = env

        def get(name: str) -> str:
            return given.get(name, "")

    if fresh:
        _prove_fresh(fresh, get)
        return f"fresh:{fresh}"
    _prove_throwaway(get)
    return "throwaway-db"
