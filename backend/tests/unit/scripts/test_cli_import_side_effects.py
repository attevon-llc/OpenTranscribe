"""``app.scripts`` has no import-time side effects; DB CLIs opt out of the 30 s timeout explicitly.

The package ``__init__`` once built the settings and the DB engine so every CLI released the
API's ``statement_timeout``. That broke DB-free subcommands on a host (``Settings()`` creates
``/app/temp``). Now each CLI calls ``release_cli_statement_timeout`` on its DB path only.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

from tests.unit.support._demo_bundle import item as _item
from tests.unit.support._demo_bundle import write_bundle as _bundle

pytestmark = pytest.mark.unit

BACKEND = Path(__file__).resolve().parents[3]
SCRIPTS = BACKEND / "app" / "scripts"
HELPER = "release_cli_statement_timeout"
DB_NAMES = {"SessionLocal", "engine", "get_db", "session_scope"}

# Any import of these raises: a DB-free path must never reach for settings or the engine.
_POISON = "import sys\nsys.modules['app.core.config'] = None\nsys.modules['app.db.base'] = None\n"


def _run(code: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", _POISON + code],
        cwd=BACKEND,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_importing_the_package_and_demo_seed_builds_no_settings_or_engine():
    probe = (
        "import app.scripts, app.scripts.demo_seed.__main__\n"
        "print(sorted(m for m in ('app.db.base','app.core.config') if sys.modules[m] is not None))\n"
    )
    result = _run(probe)

    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip().splitlines()[-1] == "[]"


def test_demo_seed_subset_runs_with_no_settings_and_no_database(tmp_path: Path):
    bundle = _bundle(tmp_path / "src", [_item("a"), _item("b")], {"ab": ["a", "b"]})
    probe = (
        "import runpy\n"
        f"sys.argv = ['demo_seed', 'subset', '--bundle', {str(bundle)!r}, '--items', 'b,a']\n"
        "runpy.run_module('app.scripts.demo_seed', run_name='__main__')\n"
    )
    result = _run(probe)

    assert result.returncode == 0, result.stderr[-2000:]
    assert [line.split("\t")[0] for line in result.stdout.splitlines()][:2] == ["b.mp4", "a.mp4"]


def test_the_helper_removes_the_engines_statement_timeout():
    probe = (
        "sys.modules.pop('app.core.config'); sys.modules.pop('app.db.base')\n"
        "from app.db.base import engine\n"
        "before = len(engine.pool.dispatch.connect)\n"
        "from app.scripts.cli_db import release_cli_statement_timeout\n"
        "release_cli_statement_timeout()\n"
        "print(before - len(engine.pool.dispatch.connect))\n"
    )
    result = _run(probe)

    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip().splitlines()[-1] == "1"


@pytest.fixture
def helper_calls(monkeypatch) -> list[str]:
    calls: list[str] = []
    monkeypatch.setattr(
        "app.scripts.cli_db.release_cli_statement_timeout", lambda: calls.append("x")
    )
    return calls


@pytest.mark.parametrize(("command", "expected"), [("import", 1), ("export", 1), ("validate", 0)])
def test_demo_seed_releases_only_for_db_commands(monkeypatch, tmp_path, command, expected):
    from app.scripts.demo_seed import __main__ as cli

    calls: list[str] = []
    monkeypatch.setattr(cli, HELPER, lambda: calls.append("x"))
    monkeypatch.setattr(cli, "_import", lambda *a, **k: 0)
    monkeypatch.setattr(cli, "_export", lambda *a, **k: 0)
    monkeypatch.setattr(cli, "load_bundle", lambda *a, **k: ("v", []))
    monkeypatch.setattr(cli, "load_conversations", lambda *a, **k: [])

    cli.main([command, "--bundle", str(tmp_path), "--manifest", str(tmp_path)])

    assert len(calls) == expected


def test_scale_dataset_releases_before_opening_the_engine(monkeypatch, helper_calls):
    from app.scripts.scale_dataset import cli

    monkeypatch.setattr("app.services.opensearch_service.client.opensearch_client", None)

    with pytest.raises(SystemExit):
        cli._stack()

    assert helper_calls == ["x"]


def _db_users() -> list[Path]:
    users = []
    for path in sorted(SCRIPTS.rglob("*.py")):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.ImportFrom)
                and (node.module or "").startswith("app.db.")
                and any(a.name in DB_NAMES for a in node.names)
            ):
                users.append(path)
                break
    return users


def test_every_script_that_opens_a_db_session_calls_the_helper():
    users = _db_users()
    assert users, "the scan found no DB-using CLI: the rule would pass vacuously"

    missing = [
        str(p.relative_to(BACKEND))
        for p in users
        if f"{HELPER}()" not in p.read_text() and p.name != "cli_db.py"
    ]

    assert missing == []
