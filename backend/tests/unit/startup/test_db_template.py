"""``fixtures/db_template.py`` without a server: the key, the build, eviction and the clone.

The admin connection is a small simulator of the catalog statements the module sends. It keeps
PostgreSQL's rules that matter here: a template cannot be dropped (``IS_TEMPLATE false`` first),
``CREATE DATABASE ... TEMPLATE`` needs the source to exist, and a name is unique. The real path
(a clone of a template built by the migrate step) is ``test_ddl_clone_isolation.py``.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures import db_template as tpl
from tests.unit.support._fake_pg_admin import CatalogDdlAdmin

_BACKEND = Path(__file__).resolve().parents[3]
_SWEEP_PATH = _BACKEND.parent / "scripts" / "lib" / "test_artifact_sweep.py"
#: A schema digest as ``schema_key`` returns one; the template takes its first 16 hex digits.
_DIGEST = hashlib.sha256(b"a migrated schema").hexdigest()
_NAME = f"ot_tpl_{_DIGEST[:16]}"
_DAY = 24 * 3600.0
_NOW = 2_000_000_000.0


class FakeAdmin(CatalogDdlAdmin):
    """The statements ``db_template`` sends, against an in-memory ``pg_database``."""

    def __init__(self, *, can_create: bool = True) -> None:
        self.can_create = can_create
        self.dbs: dict[str, dict[str, Any]] = {}
        self.sql: list[str] = []
        self.lock_held = False
        self.create_error: Exception | None = None
        self.slots_held: set[int] = set()

    def add(
        self,
        name: str,
        *,
        template: bool,
        allowconn: bool,
        note: str | None = None,
        size: int = 0,
    ) -> None:
        self.dbs[name] = {"template": template, "allowconn": allowconn, "note": note, "size": size}

    def execute(self, sql: str, params: Mapping[str, Any] | None = None) -> list[tuple[Any, ...]]:
        self.sql.append(sql)
        p = params or {}
        if sql.startswith("SELECT current_user"):
            return [("ot_test_role", self.can_create)]
        if "datistemplate AND NOT datallowconn" in sql:
            db = self.dbs.get(p["n"])
            return [(db["template"] and not db["allowconn"],)] if db else []
        if sql.startswith("SELECT datistemplate FROM"):
            db = self.dbs.get(p["n"])
            return [(db["template"],)] if db else []
        if sql.startswith("SELECT datname, shobj_description"):
            return [(n, d["note"]) for n, d in self.dbs.items()]
        if sql.startswith("SELECT pg_database_size"):
            return [(self.dbs[p["n"]]["size"],)]
        if sql == tpl._LOCK_SQL:
            assert not self.lock_held
            self.lock_held = True
            return [("",)]
        if sql == tpl._UNLOCK_SQL:
            assert self.lock_held
            self.lock_held = False
            return [(True,)]
        if sql.startswith(("SET lock_timeout", "RESET lock_timeout")):
            return []
        if sql.startswith("SELECT datname, pg_database_size(datname)"):
            return sorted(((n, d["size"]) for n, d in self.dbs.items()), key=lambda r: -r[1])
        if sql.startswith("SELECT pg_try_advisory_lock"):
            if p["i"] in self.slots_held:
                return [(False,)]
            self.slots_held.add(p["i"])
            return [(True,)]
        if sql.startswith("SELECT pg_advisory_unlock"):
            self.slots_held.discard(p["i"])
            return [(True,)]
        if sql.startswith("CREATE DATABASE") and self.create_error is not None:
            raise self.create_error
        return self.apply_ddl(sql, p)


def _ensure(admin: FakeAdmin, migrated: list[str], *, fail: bool = False) -> str:
    def migrate(database: str) -> None:
        migrated.append(database)
        if fail:
            raise tpl.TemplateUnavailableError("migrate step exited 1")

    return tpl.ensure_template(admin, _DIGEST, migrate, now=lambda: _NOW)


# --- schema_key ----------------------------------------------------------------------------------


def _tree(tmp_path: Path) -> Path:
    versions = tmp_path / "alembic" / "versions"
    versions.mkdir(parents=True)
    real = sorted((_BACKEND / "alembic" / "versions").glob("v4*.py"))[0]
    shutil.copy(real, versions / real.name)
    (tmp_path / "alembic" / "env.py").write_text("# env\n")
    (tmp_path / "app" / "db").mkdir(parents=True)
    (tmp_path / "app" / "db" / "base.py").write_text("# base\n")
    return tmp_path


def test_schema_key_is_stable_and_follows_a_revision_edit(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    first = tpl.schema_key("server_version_num=170012;", root)
    assert first == tpl.schema_key("server_version_num=170012;", root)

    revision = next((root / "alembic" / "versions").glob("*.py"))
    revision.write_text(revision.read_text() + "\n# a data-only change\n")
    assert tpl.schema_key("server_version_num=170012;", root) != first


def test_schema_key_follows_the_server_and_ignores_bytecode(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    first = tpl.schema_key("server_version_num=170012;", root)
    cache = root / "alembic" / "versions" / "__pycache__"
    cache.mkdir()
    (cache / "x.cpython-313.pyc").write_bytes(b"\x00bytecode")
    assert tpl.schema_key("server_version_num=170012;", root) == first
    assert tpl.schema_key("server_version_num=170013;", root) != first


def test_schema_key_follows_a_module_in_an_app_db_subpackage(tmp_path: Path) -> None:
    """``app/db/schema_detect/`` decides what the migrate step stamps; ``app/db/*.py`` missed it."""
    root = _tree(tmp_path)
    ladder = root / "app" / "db" / "schema_detect" / "ladder.py"
    ladder.parent.mkdir()
    ladder.write_text("RUNGS = 1\n")
    first = tpl.schema_key("server_version_num=170012;", root)
    ladder.write_text("RUNGS = 2\n")
    assert tpl.schema_key("server_version_num=170012;", root) != first


def _revision_importing(root: Path, line: str) -> None:
    (root / "alembic" / "versions" / "v900_probe.py").write_text(f"{line}\n")


def test_schema_key_follows_an_app_module_a_revision_imports_from_outside_app_db(
    tmp_path: Path,
) -> None:
    """A constant a revision reads from ``app.core`` shapes its DDL, so the key must move with it."""
    root = _tree(tmp_path)
    constants = root / "app" / "core" / "limits.py"
    constants.parent.mkdir(parents=True)
    constants.write_text("LIMIT = 1\n")
    _revision_importing(root, "from app.core.limits import LIMIT")
    first = tpl.schema_key("server_version_num=170012;", root)
    constants.write_text("LIMIT = 2\n")
    assert tpl.schema_key("server_version_num=170012;", root) != first


def test_schema_key_follows_a_submodule_imported_by_name(tmp_path: Path) -> None:
    """``from app.core import enums`` names a module, not an attribute of the package."""
    root = _tree(tmp_path)
    enums = root / "app" / "core" / "enums.py"
    enums.parent.mkdir(parents=True)
    (enums.parent / "__init__.py").write_text("")
    enums.write_text("A = 1\n")
    _revision_importing(root, "from app.core import enums")
    first = tpl.schema_key("server_version_num=170012;", root)
    enums.write_text("A = 2\n")
    assert tpl.schema_key("server_version_num=170012;", root) != first


def test_schema_key_ignores_an_app_module_no_revision_imports(tmp_path: Path) -> None:
    """The control: the key is not the whole of ``app/``, so an unrelated edit costs no rebuild."""
    root = _tree(tmp_path)
    constants = root / "app" / "core" / "limits.py"
    unrelated = root / "app" / "core" / "unrelated.py"
    constants.parent.mkdir(parents=True)
    constants.write_text("LIMIT = 1\n")
    unrelated.write_text("X = 1\n")
    _revision_importing(root, "from app.core.limits import LIMIT")
    first = tpl.schema_key("server_version_num=170012;", root)
    unrelated.write_text("X = 2\n")
    assert tpl.schema_key("server_version_num=170012;", root) == first


def test_schema_key_covers_the_real_inputs() -> None:
    """Every KEY_GLOBS pattern matches a real file, so none of them is silently dead."""
    dead = [pat for pat in tpl.KEY_GLOBS if not any(p.is_file() for p in _BACKEND.glob(pat))]
    assert len(tpl.KEY_GLOBS) == 5
    assert dead == []


# --- ensure_template -----------------------------------------------------------------------------


def test_a_missing_template_is_built_by_the_migrate_step_then_frozen() -> None:
    admin = FakeAdmin()
    migrated: list[str] = []

    assert _ensure(admin, migrated) == _NAME
    assert migrated == [f"{_NAME}_build"]
    assert admin.dbs[_NAME]["template"] is True
    assert admin.dbs[_NAME]["allowconn"] is False
    assert f"{_NAME}_build" not in admin.dbs
    assert json.loads(admin.dbs[_NAME]["note"])["built_at"] == _NOW
    assert admin.lock_held is False
    assert admin.sql.index(tpl._LOCK_SQL) < admin.sql.index(f'CREATE DATABASE "{_NAME}_build"')


def test_a_ready_template_is_reused_without_the_lock_or_a_build() -> None:
    admin = FakeAdmin()
    admin.add(_NAME, template=True, allowconn=False)
    migrated: list[str] = []

    assert _ensure(admin, migrated) == _NAME
    assert migrated == []
    assert tpl._LOCK_SQL not in admin.sql


def test_a_failed_build_leaves_no_database_and_releases_the_lock() -> None:
    admin = FakeAdmin()
    with pytest.raises(tpl.TemplateUnavailableError):
        _ensure(admin, [], fail=True)
    assert admin.dbs == {}
    assert admin.lock_held is False


def test_a_half_built_template_is_rebuilt() -> None:
    """Renamed but never frozen (the build died between the two statements): not ready."""
    admin = FakeAdmin()
    admin.add(_NAME, template=False, allowconn=True)
    admin.add(f"{_NAME}_build", template=False, allowconn=True)
    migrated: list[str] = []

    _ensure(admin, migrated)
    assert migrated == [f"{_NAME}_build"]
    assert admin.dbs[_NAME]["template"] is True


def test_only_old_templates_of_other_keys_and_dead_builds_are_evicted() -> None:
    admin = FakeAdmin()
    note = json.dumps
    old, young, unknown = (
        "ot_tpl_aaaaaaaaaaaaaaaa",
        "ot_tpl_bbbbbbbbbbbbbbbb",
        "ot_tpl_cccccccc" * 2,
    )
    admin.add(
        old,
        template=True,
        allowconn=False,
        note=note({"ot_test_template": 1, "built_at": _NOW - 8 * _DAY}),
    )
    admin.add(
        young,
        template=True,
        allowconn=False,
        note=note({"ot_test_template": 1, "built_at": _NOW - 6 * _DAY}),
    )
    admin.add(unknown, template=True, allowconn=False, note=None)
    admin.add("ot_tpl_dddddddddddddddd_build", template=False, allowconn=True)
    admin.add("ot_tpl_handmade", template=False, allowconn=True)
    admin.add("opentranscribe", template=False, allowconn=True)

    _ensure(admin, [])
    assert set(admin.dbs) == {_NAME, young, unknown, "ot_tpl_handmade", "opentranscribe"}


def test_a_role_that_cannot_create_databases_fails_with_the_fix() -> None:
    admin = FakeAdmin(can_create=False)
    with pytest.raises(tpl.TemplateUnavailableError, match='ALTER ROLE "ot_test_role" CREATEDB'):
        _ensure(admin, [])
    assert len(admin.sql) == 1, "nothing runs before the precondition passes"


# --- clone ---------------------------------------------------------------------------------------


def test_a_clone_is_a_wal_log_copy_dropped_even_when_the_body_fails() -> None:
    admin = FakeAdmin()
    admin.add(_NAME, template=True, allowconn=False)

    with pytest.raises(RuntimeError, match="test body"):
        with tpl.clone(admin, _NAME, worker="gw3", now=_NOW) as name:
            assert name in admin.dbs
            raise RuntimeError("test body")

    assert set(admin.dbs) == {_NAME}
    create = next(s for s in admin.sql if s.startswith("CREATE DATABASE"))
    assert create == f'CREATE DATABASE "{name}" TEMPLATE "{_NAME}" STRATEGY WAL_LOG'
    assert any(s.startswith(f'DROP DATABASE IF EXISTS "{name}"') for s in admin.sql)


_BIG = tpl.FILE_COPY_OVER_BYTES + 1


def test_a_failed_copy_names_the_live_clones_and_their_sizes() -> None:
    # Run 4 (D-027): 126 setup errors "No space left on device" in CREATE DATABASE, and the log
    # could not say what filled the data directory. The error now carries what was alive.
    admin = FakeAdmin()
    admin.add(_NAME, template=True, allowconn=False, size=_BIG)
    admin.add("ot_t_gw1_11_1_aaaaaaaa", template=False, allowconn=True, size=300 * 2**20)
    admin.add("ot_t_gw2_12_1_bbbbbbbb", template=False, allowconn=True, size=200 * 2**20)
    admin.add("postgres", template=False, allowconn=True, size=8 * 2**20)
    admin.create_error = OSError("No space left on device")

    with pytest.raises(OSError, match="No space left") as caught:
        with tpl.clone(admin, _NAME, worker="gw3", now=_NOW):
            pass

    notes = "\n".join(caught.value.__notes__)
    assert "2 live clone databases" in notes
    assert "ot_t_gw1_11_1_aaaaaaaa" in notes
    assert "500 MiB" in notes, "the clones' total size"
    assert "template" in notes and "FILE_COPY" in notes


def test_a_report_that_itself_fails_does_not_hide_the_copy_error() -> None:
    class Broken(FakeAdmin):
        def execute(self, sql: str, params: Mapping[str, Any] | None = None) -> list[Any]:
            if sql.startswith("SELECT datname, pg_database_size"):
                raise RuntimeError("catalog read failed")
            return super().execute(sql, params)

    admin = Broken()
    admin.add(_NAME, template=True, allowconn=False)
    admin.create_error = OSError("No space left on device")
    with pytest.raises(OSError, match="No space left"):
        with tpl.clone(admin, _NAME, worker="gw3", now=_NOW):
            pass


def test_a_file_level_copy_holds_one_of_a_bounded_set_of_slots_for_its_whole_life() -> None:
    # Run 4 (D-027): every worker copied the 392 MB library world at once, so the data volume held
    # one copy per worker. A slot caps the copies alive at once whatever the worker count.
    admin = FakeAdmin()
    admin.add(_NAME, template=True, allowconn=False, size=_BIG)
    with tpl.clone(admin, _NAME, worker="gw3", now=_NOW):
        assert len(admin.slots_held) == 1
    assert admin.slots_held == set()


def test_a_file_level_copy_waits_while_every_slot_is_taken_and_then_fails_loudly() -> None:
    admin = FakeAdmin()
    admin.add(_NAME, template=True, allowconn=False, size=_BIG)
    admin.slots_held = set(range(tpl.LARGE_CLONE_SLOTS))
    ticks = iter(range(0, 10_000, 100))

    with pytest.raises(tpl.TemplateUnavailableError, match="every one of the 8 clone slots"):
        with tpl.clone(
            admin, _NAME, worker="gw3", now=_NOW, sleep=lambda _s: None, clock=lambda: next(ticks)
        ):
            pass

    assert not any(s.startswith("CREATE DATABASE") for s in admin.sql)
    assert admin.slots_held == set(range(tpl.LARGE_CLONE_SLOTS)), "released nothing it never held"


def test_a_file_level_copy_takes_the_slot_a_finished_copy_freed() -> None:
    admin = FakeAdmin()
    admin.add(_NAME, template=True, allowconn=False, size=_BIG)
    admin.slots_held = set(range(tpl.LARGE_CLONE_SLOTS - 1))
    with tpl.clone(admin, _NAME, worker="gw3", now=_NOW):
        assert admin.slots_held == set(range(tpl.LARGE_CLONE_SLOTS))
    assert admin.slots_held == set(range(tpl.LARGE_CLONE_SLOTS - 1))


def test_a_small_copy_takes_no_slot() -> None:
    admin = FakeAdmin()
    admin.add(_NAME, template=True, allowconn=False, size=1)
    with tpl.clone(admin, _NAME, worker="gw3", now=_NOW):
        pass
    assert not any("advisory" in s for s in admin.sql)


@pytest.mark.parametrize(
    ("size", "strategy"),
    [(tpl.FILE_COPY_OVER_BYTES, "WAL_LOG"), (tpl.FILE_COPY_OVER_BYTES + 1, "FILE_COPY")],
)
def test_a_large_template_is_copied_at_file_level(size: int, strategy: str) -> None:
    # Wave W0 run 5: 192 plan tests timed out (>300 s) in a WAL_LOG copy of the 392 MB library world.
    admin = FakeAdmin()
    admin.add(_NAME, template=True, allowconn=False, size=size)

    with tpl.clone(admin, _NAME, worker="gw3", now=_NOW) as name:
        pass

    create = next(s for s in admin.sql if s.startswith("CREATE DATABASE"))
    assert create == f'CREATE DATABASE "{name}" TEMPLATE "{_NAME}" STRATEGY {strategy}'


def test_the_sweep_recognises_a_clone_and_reads_its_creation_time() -> None:
    """The fixture's name and COMMENT are the contract ``./opentr.sh test-cleanup`` reads."""
    spec = importlib.util.spec_from_file_location("test_artifact_sweep_db_template", _SWEEP_PATH)
    assert spec is not None and spec.loader is not None
    sweep = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = sweep
    spec.loader.exec_module(sweep)

    admin = FakeAdmin()
    admin.add(_NAME, template=True, allowconn=False)
    with tpl.clone(admin, _NAME, worker="gw12", now=_NOW) as name:
        note = admin.dbs[name]["note"]
    assert sweep.match_spec(name, sweep.TEST_DATABASE_SPECS).label == "ddl-clone"
    assert sweep.clone_created_epoch(note) == _NOW


# --- the migrate step ----------------------------------------------------------------------------


class _Done:
    def __init__(self, returncode: int, stderr: str = "") -> None:
        self.returncode = returncode
        self.stderr = stderr
        self.stdout = ""


def test_the_build_runs_the_compose_migrate_entry_on_the_build_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    def run(argv: list[str], **kwargs: Any) -> _Done:
        calls.append({"argv": argv, **kwargs})
        return _Done(0)

    monkeypatch.setattr(tpl.subprocess, "run", run)
    tpl.run_migrate_step(
        "ot_tpl_x_build",
        "postgresql://app:pw@db:5432/opentranscribe",
        "postgresql://owner:pw@db:5432/opentranscribe",
    )

    (call,) = calls
    assert call["argv"] == [sys.executable, "-m", "app.startup.migrate", "--no-seed"]
    assert call["cwd"] == _BACKEND
    assert call["env"]["POSTGRES_DB"] == "ot_tpl_x_build"
    assert call["env"]["DATABASE_URL"] == "postgresql://app:pw@db:5432/ot_tpl_x_build"
    assert call["env"]["MIGRATION_DATABASE_URL"] == "postgresql://owner:pw@db:5432/ot_tpl_x_build"
    assert call["timeout"] == tpl.MIGRATE_TIMEOUT_S


def test_a_failing_migrate_step_reports_its_exit_code_and_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tpl.subprocess, "run", lambda argv, **kw: _Done(1, "relation x missing"))
    with pytest.raises(tpl.TemplateUnavailableError, match=r"exited 1:\nrelation x missing"):
        tpl.run_migrate_step("b", "postgresql://u:p@h/d", "postgresql://u:p@h/d")


# --- the DDL isolation lock hook -----------------------------------------------------------------


class _Conn:
    """Just enough connection for the hook's first checks; ``dialect`` means it looked further."""

    def __init__(self, engine: Any) -> None:
        self.engine = engine

    @property
    def dialect(self) -> Any:
        raise AssertionError("the hook went on to lock this connection")


def test_the_ddl_lock_hook_leaves_a_private_engine_alone() -> None:
    """An advisory lock is local to its database: a hold in a clone would protect nothing."""
    from sqlalchemy import create_engine

    from tests.fixtures import db_locks

    private = create_engine("postgresql://u:p@127.0.0.1:1/ot_t_x")
    shared = create_engine("postgresql://u:p@127.0.0.1:1/opentranscribe")
    db_locks.register_private_engine(private)

    db_locks._take_shared_before_first_statement(_Conn(private), None, "SELECT 1", {}, None, False)
    assert db_locks.held_mode() is None
    with pytest.raises(AssertionError, match="went on to lock"):
        db_locks._take_shared_before_first_statement(
            _Conn(shared), None, "SELECT 1", {}, None, False
        )


class _Interrupt(BaseException):
    """What pytest-timeout raises in the main thread: a BaseException, not an Exception."""


def test_an_interrupted_statement_does_not_turn_the_cleanup_into_a_pending_rollback() -> None:
    # Wave W0 run 3: pytest-timeout fired inside clone()'s CREATE DATABASE. SQLAlchemy invalidates
    # a connection on a non-Exception, so the `finally` drop raised PendingRollbackError, hid the
    # timeout behind it in 40 setup errors, and left the copy behind.
    from sqlalchemy import create_engine
    from sqlalchemy import event

    engine = create_engine("sqlite://")
    interrupt = {"armed": True}

    def _fire(*_args: Any) -> None:
        # Inside the driver call, where the alarm lands in production.
        if interrupt["armed"]:
            interrupt["armed"] = False
            raise _Interrupt

    event.listen(engine, "do_execute", _fire)
    event.listen(engine, "do_execute_no_params", _fire)

    with engine.connect() as conn:
        admin = tpl.ConnectionAdmin(conn)
        with pytest.raises(_Interrupt):
            admin.execute("SELECT 1")
        assert conn.invalidated
        assert admin.execute("SELECT 2") == [(2,)]
    engine.dispose()
