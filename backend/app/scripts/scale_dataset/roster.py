"""The roster: for each active bot, who it is and what it can reach (plan 7.4).

Fed while the library is built, so it never re-reads the database. ``own_canaries`` are phrases only
the bot's own files contain; ``foreign_canaries`` belong to another bot, so a search for one must
come back empty for this bot (the cross-tenant check).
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
        self.files: dict[int, list[dict[str, str]]] = {n: [] for n in range(1, active + 1)}
        self.shared: dict[int, list[str]] = {n: [] for n in range(1, active + 1)}

    def note_file(self, n: int, file_uuid: str, canary: str) -> None:
        """Remember a file of user ``n`` (only the first ``SAMPLE_FILES`` are kept)."""
        if n in self.files and len(self.files[n]) < SAMPLE_FILES:
            self.files[n].append({"file_uuid": file_uuid, "canary": canary})

    def note_share(self, target: int, collection_uuid: str) -> None:
        """Remember that a collection was shared with user ``target``."""
        if target in self.shared:
            self.shared[target].append(collection_uuid)

    def rows(self, emails: dict[int, str], groups: dict[int, str]) -> list[dict[str, Any]]:
        """One roster line per active bot."""
        out = []
        for n in range(1, self.active + 1):
            other = self.files[n % self.active + 1] if self.active > 1 else []
            out.append(
                {
                    "user": n,
                    "email": emails[n],
                    "persona": persona_for(n - 1, self.active),
                    "group": groups[n],
                    "owned_files": [f["file_uuid"] for f in self.files[n]],
                    "shared_collections": self.shared[n],
                    "own_canaries": [f["canary"] for f in self.files[n][:CANARIES]],
                    "foreign_canaries": [f["canary"] for f in other[:CANARIES]],
                }
            )
        return out
