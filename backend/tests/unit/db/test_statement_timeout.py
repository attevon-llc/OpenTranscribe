"""The API process bounds every statement with Postgres ``statement_timeout``.

Nothing set one anywhere (#1337 M2 #5: API transactions of 120-292 s of short
statements, and ``profiles.list`` running 108-266 s against a 60 s client timeout).
``DB_STATEMENT_TIMEOUT_MS`` is applied per session by a pool ``connect`` event, the way
the idle-in-transaction backstop already is. The coded default is ON (30000) and compose does
not restate it; the processes whose work is long release it (Celery, the app.scripts CLIs),
and the migration engine never installs it.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy import text

from app.db.base import engine as app_engine

pytestmark = pytest.mark.unit

BACKEND = Path(__file__).resolve().parents[3]


def _show_statement_timeout(timeout_ms: int) -> str:
    from app.db.migration_connection import install_statement_timeout

    eng = install_statement_timeout(create_engine(app_engine.url), timeout_ms)
    try:
        with eng.connect() as conn:
            return str(conn.execute(text("SHOW statement_timeout")).scalar())
    finally:
        eng.dispose()


def test_a_configured_timeout_is_set_on_every_connection():
    assert _show_statement_timeout(1500) == "1500ms"


def test_zero_installs_nothing():
    assert _show_statement_timeout(0) == "0"


def test_the_coded_default_is_thirty_seconds():
    from app.core.settings.settings_capacity import CapacitySettings

    assert CapacitySettings.model_fields["DB_STATEMENT_TIMEOUT_MS"].default == 30000


def test_the_coded_pool_defaults_are_the_compose_values():
    from app.core.settings.settings_capacity import CapacitySettings

    fields = CapacitySettings.model_fields
    assert (fields["DB_POOL_SIZE"].default, fields["DB_MAX_OVERFLOW"].default) == (15, 15)


def test_the_api_engine_applies_the_setting():
    """``app.db.base`` wires ``DB_STATEMENT_TIMEOUT_MS`` into the shared engine."""
    probe = (
        "from sqlalchemy import text\n"
        "from app.db.base import engine\n"
        "with engine.connect() as c:\n"
        "    print(c.execute(text('SHOW statement_timeout')).scalar())\n"
    )
    env = {**os.environ, "DB_STATEMENT_TIMEOUT_MS": "1500"}
    result = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip().splitlines()[-1] == "1500ms"


def test_compose_does_not_restate_the_coded_defaults():
    """One place holds each number: no service lists a default the code already owns."""
    import yaml

    services = yaml.safe_load((BACKEND.parent / "docker-compose.yml").read_text())["services"]
    backend_env = services["backend"]["environment"]
    keys = {item.split("=", 1)[0] for item in backend_env}
    assert not keys & {"DB_POOL_SIZE", "DB_MAX_OVERFLOW", "DB_STATEMENT_TIMEOUT_MS"}


def test_release_removes_the_listener_and_a_second_release_is_a_no_op():
    from app.db.migration_connection import install_statement_timeout
    from app.db.migration_connection import release_statement_timeout

    eng = create_engine("sqlite://")
    install_statement_timeout(eng, 30000)
    assert release_statement_timeout(eng) is True
    assert release_statement_timeout(eng) is False
    install_statement_timeout(eng, 30000)
    assert release_statement_timeout(eng) is True


def test_release_stops_the_set_on_new_connections():
    from app.db.migration_connection import install_statement_timeout
    from app.db.migration_connection import release_statement_timeout

    eng = create_engine("sqlite://")
    baseline = len(eng.pool.dispatch.connect)
    install_statement_timeout(eng, 30000)
    assert len(eng.pool.dispatch.connect) == baseline + 1
    release_statement_timeout(eng)
    assert len(eng.pool.dispatch.connect) == baseline


def test_a_celery_worker_releases_the_api_bound():
    """Worker and beat start-up, and every prefork child, drop the 30 s bound (tasks run longer)."""
    from app.core import celery_worker_lifecycle as lifecycle

    class Recorder:
        def __init__(self) -> None:
            self.receivers: list[object] = []

        def connect(self, receiver: object) -> None:
            self.receivers.append(receiver)

    import celery.signals as signals

    names = (
        "worker_init",
        "beat_init",
        "worker_process_init",
        "worker_process_shutdown",
        "worker_shutdown",
    )
    originals = {n: getattr(signals, n) for n in names}
    recorders = {n: Recorder() for n in names}
    try:
        for n, rec in recorders.items():
            setattr(signals, n, rec)
        lifecycle.connect_signals()
    finally:
        for n, original in originals.items():
            setattr(signals, n, original)

    assert lifecycle.release_worker_statement_timeout in recorders["worker_init"].receivers
    assert lifecycle.release_worker_statement_timeout in recorders["beat_init"].receivers


def test_the_app_engine_is_released_when_a_worker_starts():
    from app.core.celery_worker_lifecycle import release_worker_statement_timeout
    from app.db import base
    from app.db.migration_connection import install_statement_timeout

    install_statement_timeout(base.engine, 30000)
    assert len(base.engine.pool.dispatch.connect) >= 1
    before = len(base.engine.pool.dispatch.connect)
    release_worker_statement_timeout()
    assert len(base.engine.pool.dispatch.connect) == before - 1


def test_the_migration_engine_never_installs_a_timeout():
    from app.db.migration_connection import create_migration_engine

    eng = create_migration_engine("sqlite://")
    assert not any("statement_timeout" in repr(f) for f in eng.pool.dispatch.connect)


def test_the_scripts_cli_helper_releases_the_bound():
    """``python -m app.scripts.<tool>`` runs long statements; each DB CLI opts out explicitly."""
    probe = (
        "from app.db.base import engine\n"
        "before = len(engine.pool.dispatch.connect)\n"
        "import app.scripts\n"
        "assert len(engine.pool.dispatch.connect) == before, 'import must not release'\n"
        "from app.scripts.cli_db import release_cli_statement_timeout\n"
        "release_cli_statement_timeout()\n"
        "print(before - len(engine.pool.dispatch.connect))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=BACKEND,
        env=os.environ,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip().splitlines()[-1] == "1"


def test_a_negative_value_is_floored_to_off(monkeypatch):
    from app.core.config import Settings

    monkeypatch.setenv("DB_STATEMENT_TIMEOUT_MS", "-5")
    assert Settings().DB_STATEMENT_TIMEOUT_MS == 0
