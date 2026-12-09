"""The isolation rule every subcommand that writes shares: an isolated, declared target only.

Refuses unless the target is declared isolated (``--fresh NAME`` or ``--throwaway-db``) AND does
not resolve to the shared dev stack's ports. There is deliberately no override flag.
"""

from __future__ import annotations

from app.scripts.corpus_injection import env as inj_env


class NotIsolatedError(RuntimeError):
    """The target was not declared a throwaway or ``--fresh`` database."""


def require_isolated_target(fresh: str | None, throwaway: bool) -> str:
    """Return the declared target's label, or raise unless exactly one isolation declaration is given and the port is not the dev stack's."""
    if bool(fresh) == bool(throwaway):
        raise NotIsolatedError(
            "Declare the target: exactly one of --fresh NAME or --throwaway-db. "
            "Seeding a database that is not explicitly isolated is refused."
        )
    inj_env.guard_live_stack(allow=False)
    return f"fresh:{fresh}" if fresh else "throwaway-db"
