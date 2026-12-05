"""``operator`` queries: search syntax whose result set is exact (#1076 SQ-E).

Scored as set precision and recall both equal to 1.0, not nDCG. Only operators whose gold
follows from session metadata alone are generated (``date:`` and a quoted title phrase), so
the gold set is exact by construction rather than by reading the transcripts. ``speaker:``,
``tag:`` and ``collection:`` need metadata the synthetic corpus does not carry and are not
faked here.
"""

from __future__ import annotations

from collections import defaultdict

from .model import PlannedQuery
from .org import Org
from .rng import Rng

#: A quoted team label is a title phrase the renderer writes into every one of that
#: team's session titles and nowhere else.
RULE_DATE = "R8-operator-date"
RULE_TEAM = "R8-operator-quoted-team"
RULE_TEAM_DATE = "R8-operator-team-and-date"


def _query(index: int, rule: str, text: str, gold: list[str], team_id: str | None) -> PlannedQuery:
    return PlannedQuery(
        query_id=f"op-{index:05d}",
        query_class="operator",
        surface="syntax",
        rule=rule,
        text=text,
        gold_files=sorted(gold),
        answer=None,
        answer_kind="file_set",
        team_id=team_id,
    )


def plan_operator(org: Org, rng: Rng, count: int) -> list[PlannedQuery]:
    """Up to ``count`` operator queries, cycling the three rules deterministically."""
    by_date: dict[str, list[str]] = defaultdict(list)
    by_team: dict[str, list[str]] = defaultdict(list)
    by_team_date: dict[tuple[str, str], list[str]] = defaultdict(list)
    for session in org.sessions:
        by_date[session.date].append(session.file_uuid)
        by_team[session.team_id].append(session.file_uuid)
        by_team_date[(session.team_id, session.date)].append(session.file_uuid)

    dates = sorted(by_date)
    teams = sorted(by_team)
    pairs = sorted(by_team_date)
    out: list[PlannedQuery] = []
    for index in range(count):
        rule = (RULE_DATE, RULE_TEAM, RULE_TEAM_DATE)[index % 3]
        if rule == RULE_DATE:
            date = rng.choice(dates)
            out.append(_query(index, rule, f"date:{date}", by_date[date], None))
        elif rule == RULE_TEAM:
            team_id = rng.choice(teams)
            label = org.teams[team_id].label.title()
            out.append(_query(index, rule, f'"{label}"', by_team[team_id], team_id))
        else:
            team_id, date = rng.choice(pairs)
            label = org.teams[team_id].label.title()
            gold = by_team_date[(team_id, date)]
            out.append(_query(index, rule, f'"{label}" date:{date}', gold, team_id))
    return out
