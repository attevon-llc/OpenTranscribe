"""``known_item`` queries: the user remembers a title (#1076 SQ-E).

The rendered title is ``"{Team Label} — {series kind} #{n}"`` (``render.py``), so a title
fragment names exactly one session whenever that title is unique in the org. Gold is that
one file, known by construction. This scores title boosts and autocomplete-to-result.
"""

from __future__ import annotations

from collections import Counter

from .model import PlannedQuery
from .org import Org
from .org import Session
from .rng import Rng


def session_title(org: Org, session: Session) -> str:
    """The title ``render.py`` gives this session (kept in step by a unit test)."""
    team = org.teams[session.team_id]
    return f"{team.label.title()} — {session.series_kind} #{session.session_index + 1}"


def plan_known_item(org: Org, rng: Rng, count: int) -> list[PlannedQuery]:
    """Up to ``count`` title-fragment queries, each with exactly one gold file."""
    titles = {s.file_uuid: session_title(org, s) for s in org.sessions}
    seen = Counter(titles.values())
    candidates = [s for s in org.sessions if seen[titles[s.file_uuid]] == 1]
    out: list[PlannedQuery] = []
    for session in rng.sample(candidates, min(count, len(candidates))):
        team = org.teams[session.team_id]
        # Drop the "the " the label starts with: nobody types the article.
        label = team.label.title().removeprefix("The ")
        text = f"{label} {session.series_kind} {session.session_index + 1}"
        out.append(
            PlannedQuery(
                query_id=f"ki-{len(out):05d}",
                query_class="known_item",
                surface="title_fragment",
                rule="R7-known-item-title",
                text=text,
                gold_files=[session.file_uuid],
                answer=None,
                answer_kind="file",
                team_id=session.team_id,
                series_id=session.series_id,
            )
        )
    return out
