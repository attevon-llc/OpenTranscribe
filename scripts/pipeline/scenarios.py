"""The rehearsal as one leg per scenario: ``legs.toml``'s serial ``rehearse-serial`` leg, expanded.

The scenario ids are the rehearsal's own (``rh_scenario_ids`` in ``scripts/release/rehearse-scenarios.sh``),
so a release that has more upgrade sources gets more legs without a table edit. Each scenario runs
``65-rehearse.sh --scenario <id>``; ``rh-verdict`` (``--verdict-only``) records the criteria after
all of them, whatever their verdicts. A scenario stack is host network churn, which breaks a browser
phase beside it, so every scenario leg waits for ``3-pki`` to end, and one that takes no GPU card
(``test`` holds them all) waits for ``test`` too: ordering only. The serial leg stays reachable as ``--only rehearse-serial``
for a host with one card.
"""

from __future__ import annotations

import dataclasses
import os
import re
import subprocess
from collections.abc import Collection
from pathlib import Path

from .model import Leg, Table, TableError

SERIAL = 'rehearse-serial'
VERDICT = 'rh-verdict'
RESET = 'rehearse-reset'
PREWARM = 'prewarm-from'
PKI = '3-pki'
TEST = 'test'
_SCRIPT = 'scripts/release/65-rehearse.sh'
#: The verdict goes through release.sh so run_stage writes `.release/<v>/steps/rehearse` at HEAD
#: (70-tag reads that row); the reset clears only that row when the round starts.
_VERDICT_COMMAND = 'scripts/release/release.sh rehearse {version} --verdict-only'
_RESET_COMMAND = 'scripts/release/release.sh reset {version} --only rehearse --yes'
_STATE_DIR = 'OT_REHEARSE_STATE_DIR="$OT_PIPELINE_OUT/rehearse"'
#: A round rehearses the commit it pinned (``--expect-head``), so the scenarios install HEAD itself
#: from a loopback server with the signature check on (``rehearse-local-source.sh``). The default
#: ``origin`` source installs what origin holds and refuses (3) unless that is HEAD, which a local
#: candidate never is under the no-push rule; an operator who sets the variable keeps their choice.
_SOURCE = 'RELEASE_REHEARSE_SOURCE="${RELEASE_REHEARSE_SOURCE:-local}"'
_ENV = f'{_SOURCE} {_STATE_DIR}'
_IDS_COMMAND = 'source scripts/release/rehearse-scenarios.sh; rh_scenario_ids'
#: Seconds one scenario is predicted and allowed to take (the serial leg's 5300 s split by weight).
_EXPECTED_S = {'D': 300, 'B-stock': 900, 'A-std': 1200, 'C': 600, 'H': 900}
_DEFAULT_EXPECTED_S = 900
_TIMEOUT_S = 7200
_SAFE = re.compile(r'[^A-Za-z0-9.-]+')


def scenario_ids(repo: Path) -> list[str]:
    """The scenario ids, in the rehearsal's serial order (a note after a tab is dropped)."""
    done = subprocess.run(
        ['bash', '-c', _IDS_COMMAND],
        cwd=repo,
        env={**os.environ, 'REPO_ROOT': str(repo)},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    ids = [line.split()[0] for line in done.stdout.splitlines() if line.strip()]
    if done.returncode != 0 or not ids:
        raise TableError(f'cannot list the rehearsal scenarios: {done.stderr.strip() or "no ids"}')
    return ids


def leg_id(scenario: str) -> str:
    """The pipeline leg id of one scenario (also its log file name)."""
    return f'rh-{_SAFE.sub("-", scenario)}'


def _resources(scenario: str, old_blocks: dict[str, str]) -> tuple[str, ...]:
    if scenario in ('B-stock', 'A-std'):
        return ('stock', 'gpu')
    if scenario == 'D':
        return ()
    if scenario == 'H':
        # install-gpu.sh refuses a card any other compute process uses: hold the whole card.
        return ('gpu:card',)
    block = {'A-tiny': 'rh-a-tiny', 'A-small': 'rh-a-small', 'C': 'rh-c', 'O': 'rh-o'}.get(
        scenario
    ) or old_blocks[scenario]
    # C is a lite stack, O runs CPU-only and A-tiny installs with --cpu: their block and no card.
    if scenario in ('C', 'O', 'A-tiny'):
        return (f'ports:{block}',)
    return ('gpu', f'ports:{block}')


def _after(scenario: str, ids: list[str]) -> tuple[str, ...]:
    if scenario == 'A-std':
        return tuple(leg_id(s) for s in ('D', 'B-stock') if s in ids)
    # O builds its package from the model cache D leaves.
    if scenario in ('A-tiny', 'A-small', 'O') and 'D' in ids:
        return (leg_id('D'),)
    # H waits for no scenario: it reads the live model cache and binds no stock port, and its
    # `gpu:card` keeps every other leg off its card while it runs.
    return ()


def _waits(resources: tuple[str, ...], present: Collection[str]) -> tuple[str, ...]:
    """The legs of the table (``present``) whose browser phases the scenario's stack must not meet."""
    takes_a_card = any(r.startswith('gpu') for r in resources)
    blockers = (PKI,) if takes_a_card else (PKI, TEST)
    return tuple(leg for leg in blockers if leg in present)


def scenario_legs(
    ids: list[str], template: Leg, *, prewarm: bool = False, present: Collection[str] = ()
) -> list[Leg]:
    """One leg per scenario id, then ``rh-verdict`` after all of them and ``rehearse-reset``.

    Every leg keeps the template's deps (``build`` and ``preflight``), so no scenario starts before
    the images it rehearses exist. ``prewarm`` makes only the Scenario B legs also depend on
    ``prewarm-from`` (the pre-pull of the upgrade sources' images); ``expand`` sets it only when
    the table has that leg. ``present`` names the table's legs, for :func:`_waits`.
    """
    base = tuple(d for d in template.deps if d != PREWARM)
    others = [s for s in ids if s.startswith('B-') and s != 'B-stock']
    old_blocks = {s: f'rh-b-{n}' for n, s in enumerate(others, start=1)}

    def one(
        leg_key: str,
        description: str,
        command: str,
        after: tuple[str, ...],
        resources: tuple[str, ...],
        expected_s: int,
        cpu: int,
        deps: tuple[str, ...] = base,
    ) -> Leg:
        return dataclasses.replace(
            template,
            id=leg_key,
            deps=deps,
            description=description,
            command=command,
            matrix=None,
            modes=('round',),
            after=after,
            resources=resources,
            cpu=cpu,
            cacheable=False,
            expected_s=expected_s,
            timeout_s=_TIMEOUT_S,
        )

    legs = [
        one(
            leg_id(s),
            f'deployment rehearsal, scenario {s}',
            f'{_ENV} {_SCRIPT} --scenario {s} {{version}}',
            (*_after(s, ids), *_waits(_resources(s, old_blocks), present)),
            _resources(s, old_blocks),
            _EXPECTED_S.get(s, _DEFAULT_EXPECTED_S),
            template.cpu,
            (*base, PREWARM) if prewarm and s.startswith('B-') else base,
        )
        for s in ids
    ]
    reset = one(
        RESET,
        "deployment rehearsal: clear this version's rehearse ledger row before the round records it",
        _RESET_COMMAND,
        (),
        (),
        5,
        1,
        (),
    )
    verdict = one(
        VERDICT,
        'deployment rehearsal: record every criterion from the scenario results',
        f'{_STATE_DIR} {_VERDICT_COMMAND}',
        (*(x.id for x in legs), RESET),
        (),
        60,
        1,
    )
    return [*legs, reset, verdict]


def expand(table: Table, ids: list[str], *, keep_serial: bool = False) -> Table:
    """``table`` with ``rehearse-serial`` replaced by the scenario legs (kept when asked for)."""
    serial = table.legs.get(SERIAL)
    if serial is None:
        return table
    legs: dict[str, Leg] = {}
    for key, leg in table.legs.items():
        if key != SERIAL:
            legs[key] = leg
            continue
        if keep_serial:
            legs[key] = leg
        scenarios = scenario_legs(ids, serial, prewarm=PREWARM in table.legs, present=table.legs)
        legs.update({new.id: new for new in scenarios})
    return Table(legs, table.tracks)
