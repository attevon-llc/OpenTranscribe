"""The roster: for each active bot, who it is and what it can reach (plan 7.4).

Fed while the library is built, so it never re-reads the database. ``own_canaries`` are phrases only
the bot's own files contain; ``foreign_files`` and ``foreign_canaries`` belong to other bots and sit in no collection shared
with this bot, so asking for one must be refused and a search for one must come back empty (the
cross-tenant check). Bots do share collections with each other: a file the bot was legitimately
given is not a tenancy probe.
"""

from __future__ import annotations

from typing import Any

PERSONA_SHARES: tuple[tuple[str, float], ...] = (
    ("viewer", 0.55),
    ("editor", 0.15),
    ("chat", 0.10),
    ("ws", 0.10),
    ("pipeline", 0.10),
)
SAMPLE_FILES = 20
CANARIES = 3


def persona_for(position: int, active: int) -> str:
    """Persona of the ``position``-th (0-based) of ``active`` bots, by the plan's shares."""
    edge = 0.0
    for name, share in PERSONA_SHARES:
        edge += share
        if position < round(edge * active):
            return name
    return PERSONA_SHARES[-1][0]


class RosterCollector:
    """Collects the roster fields of the first ``active`` users as files and shares are built."""

    def __init__(self, active: int) -> None:
        """Track the users ``1..active``."""
        self.active = active
        self.files: dict[int, list[dict[str, Any]]] = {n: [] for n in range(1, active + 1)}
        self.shared: dict[int, list[str]] = {n: [] for n in range(1, active + 1)}

    def note_file(
        self, n: int, file_uuid: str, canary: str, shared_with: tuple[int, ...] = ()
    ) -> None:
        """Remember a file of user ``n`` (only the first ``SAMPLE_FILES`` are kept).

        ``shared_with`` are the users (by number) its collection is shared with.
        """
        if n in self.files and len(self.files[n]) < SAMPLE_FILES:
            self.files[n].append(
                {"file_uuid": file_uuid, "canary": canary, "shared_with": shared_with}
            )

    def _foreign(self, n: int) -> list[dict[str, Any]]:
        """Files of the other bots, nearest first, that bot ``n`` may not reach."""
        others = [self.files[(n + step - 1) % self.active + 1] for step in range(1, self.active)]
        return [f for files in others for f in files if n not in f["shared_with"]][:CANARIES]

    def note_share(self, target: int, collection_uuid: str) -> None:
        """Remember that a collection was shared with user ``target``."""
        if target in self.shared:
            self.shared[target].append(collection_uuid)

    def rows(self, emails: dict[int, str], groups: dict[int, str]) -> list[dict[str, Any]]:
        """One roster line per active bot."""
        out = []
        for n in range(1, self.active + 1):
            foreign = self._foreign(n)
            out.append(
                {
                    "user": n,
                    "email": emails[n],
                    "persona": persona_for(n - 1, self.active),
                    "group": groups[n],
                    "owned_files": [f["file_uuid"] for f in self.files[n]],
                    "shared_collections": self.shared[n],
                    "own_canaries": [f["canary"] for f in self.files[n][:CANARIES]],
                    "foreign_files": [f["file_uuid"] for f in foreign],
                    "foreign_canaries": [f["canary"] for f in foreign],
                }
            )
        return out
