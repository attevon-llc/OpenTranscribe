"""The duty cycle: ``pace = busy × (100 − pct) / pct``; 100% never pauses (§1.2)."""

from __future__ import annotations

import itertools

import pytest

from app.services.voiceprint_upgrade import runner
from app.services.voiceprint_upgrade.step_types import StepResult
from app.services.voiceprint_upgrade.step_types import pace_seconds

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("busy", "pct", "pace"), [(4.0, 25, 12.0), (4.0, 100, 0.0), (4.0, 5, 76.0), (0.0, 25, 0.0)]
)
def test_pace_is_the_duty_cycle(busy, pct, pace):
    assert pace_seconds(busy, pct) == pytest.approx(pace)


def test_a_step_is_paced_by_its_own_busy_time_and_the_runs_throttle(
    monkeypatch, db_session, normal_user
):
    from tests.unit.support._vpu_fakes import install

    world = install(monkeypatch, db_session, normal_user.id)
    run = world.run()  # throttle 25 by default
    monkeypatch.setitem(runner.PHASES, runner.Phase.PREPARE, lambda r: StepResult.pace())
    ticks = itertools.count(start=100.0, step=4.0)
    outcome = runner.run_one_step(run.uuid, clock=lambda: next(ticks))
    assert outcome.countdown == pytest.approx(12.0)


def test_a_wait_is_not_paced(monkeypatch, db_session, normal_user):
    from tests.unit.support._vpu_fakes import install

    world = install(monkeypatch, db_session, normal_user.id)
    run = world.run()
    monkeypatch.setitem(runner.PHASES, runner.Phase.PREPARE, lambda r: StepResult.wait(7.5))
    ticks = itertools.count(start=0.0, step=100.0)
    assert runner.run_one_step(run.uuid, clock=lambda: next(ticks)).countdown == 7.5
