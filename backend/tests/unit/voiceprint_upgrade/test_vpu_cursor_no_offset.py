"""Keyset paging only, and a step's statement count does not grow with its speakers.

* No ``.offset(`` call and no ``OFFSET`` in any SQL text of the upgrade (AST scan).
* One embed step over a file of 2 speakers and one over a file of 20 issue the same number of
  statements: nothing is queried per speaker.
"""

from __future__ import annotations

import ast
import functools
from pathlib import Path

import pytest
from sqlalchemy import event
from sqlalchemy import text

from app.services.voiceprint_upgrade.runner import run_one_step
from tests.unit.support._vpu_fakes import SOURCE
from tests.unit.support._vpu_fakes import drive
from tests.unit.support._vpu_fakes import install
from tests.unit.support._vpu_fakes import install_identity_fakes

pytestmark = pytest.mark.unit

PACKAGE = Path(__file__).resolve().parents[3] / "app" / "services" / "voiceprint_upgrade"


@functools.cache
def _offenders() -> list[str]:
    found = []
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "offset":
                found.append(f"{path.name}:{node.lineno} .offset(")
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if " OFFSET " in f" {node.value.upper()} " and "SELECT" in node.value.upper():
                    found.append(f"{path.name}:{node.lineno} OFFSET")
    return found


def test_no_statement_of_the_upgrade_pages_with_offset():
    assert list(PACKAGE.rglob("*.py")), "the scan found no module"
    assert _offenders() == []


def _statements_of_one_embed_step(world, db_session, speakers: int) -> int:
    f = world.file()
    for _ in range(speakers):
        world.speaker(f)
    run = world.run()
    drive(world, run, until="embed_3")
    count = [0]

    def tick(*_args):
        count[0] += 1

    bind = db_session.connection()
    event.listen(bind, "before_cursor_execute", tick)
    try:
        run_one_step(run.uuid)
    finally:
        event.remove(bind, "before_cursor_execute", tick)
    assert len(world.items(run)) == speakers and all(
        status == "done" for status, _ in world.items(run).values()
    ), "the step did not embed the whole file"
    # Close this run so the next one can open (one open run at a time).
    db_session.execute(
        text(
            "UPDATE voiceprint_upgrade_run SET state = 'complete', finished_at = now() WHERE id = :r"
        ),
        {"r": run.id},
    )
    world.os.docs[SOURCE].clear()
    return count[0]


def test_one_step_issues_the_same_statements_for_2_and_20_speakers(
    monkeypatch, db_session, normal_user
):
    world = install(monkeypatch, db_session, normal_user.id)
    install_identity_fakes(world, monkeypatch)
    small = _statements_of_one_embed_step(world, db_session, 2)
    large = _statements_of_one_embed_step(world, db_session, 20)
    assert small > 0
    assert large == small, f"{small} statements for 2 speakers, {large} for 20: a query per row"
