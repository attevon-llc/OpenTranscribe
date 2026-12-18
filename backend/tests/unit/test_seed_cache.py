"""``fixtures/seed_cache.py`` without a server: the key, the handle, the build, eviction, and the
deferred foreign keys.

Two small simulators stand in for PostgreSQL: ``FakeAdmin`` for the ``pg_database`` statements
on the maintenance connection (a template cannot be dropped, a name is unique, a copy needs its
source), ``FakeCatalog`` for the build database's foreign keys and tables. The real path is
``test_seed_cache_db.py``.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import uuid
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from types import ModuleType
from types import SimpleNamespace
from typing import TYPE_CHECKING
from typing import Any
from typing import cast

import pytest

from tests.fixtures import seed_cache as sc
from tests.unit.support._fake_pg_admin import CatalogDdlAdmin

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

_BASE = "ot_tpl_0123456789abcdef"
_KEY = hashlib.sha256(b"a seed").hexdigest()
_NAME = f"ot_seed_{_KEY[:16]}"
_DAY = 24 * 3600.0
_NOW = 2_000_000_000.0


def _recipe(conn: Any) -> dict[str, Any]:
    return {"user": 7, "files": [1, 2, 3], "salt": "ab12"}


_SEED = sc.Seed(_recipe)


class FakeAdmin(CatalogDdlAdmin):
    """The statements ``seed_cache`` sends to the maintenance database."""

    def __init__(self) -> None:
        self.dbs: dict[str, dict[str, Any]] = {
            _BASE: {"template": True, "allowconn": False, "note": None}
        }
        self.sql: list[str] = []
        self.locks: list[str] = []

    def add(self, name: str, *, template: bool = True, note: str | None = None) -> None:
        self.dbs[name] = {"template": template, "allowconn": not template, "note": note}

    def execute(self, sql: str, params: Mapping[str, Any] | None = None) -> list[tuple[Any, ...]]:
        self.sql.append(sql)
        p = params or {}
        if sql.startswith("SELECT current_user"):
            return [("ot_test_role", True)]
        if sql.startswith("SELECT datistemplate AND NOT datallowconn, shobj_description"):
            db = self.dbs.get(p["n"])
            return [(db["template"] and not db["allowconn"], db["note"])] if db else []
        if sql.startswith("SELECT datistemplate FROM"):
            db = self.dbs.get(p["n"])
            return [(db["template"],)] if db else []
        if sql.startswith("SELECT datname, shobj_description"):
            return [(n, d["note"]) for n, d in self.dbs.items()]
        if sql == sc._LOCK_SQL:
            assert not self.locks, "the build lock is not re-entrant"
            self.locks.append(p["k"])
            return [("",)]
        if sql == sc._UNLOCK_SQL:
            assert self.locks == [p["k"]]
            self.locks.clear()
            return [(True,)]
        if sql.startswith(("SET lock_timeout", "RESET lock_timeout")):
            return []
        return self.apply_ddl(sql, p)


def _ensure(
    admin: FakeAdmin,
    built: list[str],
    *,
    seed: sc.Seed = _SEED,
    key: str = _KEY,
    now: float = _NOW,
    handle: Any = None,
) -> sc.SeedTemplate:
    def build(database: str) -> Any:
        assert admin.dbs[database]["template"] is False, "the recipe runs on the build copy"
        built.append(database)
        return seed.recipe(cast("Connection", None)) if handle is None else handle

    return sc.ensure_seed(admin, seed, key, _BASE, build, now=lambda: now)


def _note(recipe_id: str, key: str, built_at: float) -> str:
    return sc.seed_note(recipe_id, key, built_at, {"user": 1})


# --- the key -------------------------------------------------------------------------------------


def _load(path: Path, body: str) -> ModuleType:
    path.write_text(body)
    spec = importlib.util.spec_from_file_location(f"seed_recipe_{uuid.uuid4().hex}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_RECIPE_SOURCE = "def seed(conn):\n    return {'n': 1}\n"


def test_the_key_is_stable_and_follows_the_recipe_source(tmp_path: Path) -> None:
    module = _load(tmp_path / "plan_recipe.py", _RECIPE_SOURCE)
    first = sc.key_for(sc.Seed(module.seed), _BASE)
    assert first == sc.key_for(sc.Seed(module.seed), _BASE)

    edited = _load(tmp_path / "plan_recipe.py", _RECIPE_SOURCE + "# one more row\n")
    assert sc.key_for(sc.Seed(edited.seed), _BASE) != first


def test_the_key_follows_the_sources_the_base_and_this_module(tmp_path: Path) -> None:
    module = _load(tmp_path / "plan_recipe.py", _RECIPE_SOURCE)
    helper = _load(tmp_path / "plan_helper.py", "def write(conn):\n    pass\n")
    seed = sc.Seed(module.seed, sources=(helper.write,))
    first = sc.key_for(seed, _BASE)

    assert sc.Path(sc.__file__).resolve() in seed.source_files()
    assert sc.key_for(seed, "ot_tpl_fedcba9876543210") != first
    _load(tmp_path / "plan_helper.py", "def write(conn):\n    conn.execute('x')\n")
    assert sc.key_for(seed, _BASE) != first


def test_only_a_time_relative_seed_is_keyed_on_the_day(tmp_path: Path) -> None:
    module = _load(tmp_path / "plan_recipe.py", _RECIPE_SOURCE)
    monday, tuesday = (lambda: date(2026, 12, 14)), (lambda: date(2026, 12, 15))

    fixed = sc.Seed(module.seed)
    assert sc.key_for(fixed, _BASE, monday) == sc.key_for(fixed, _BASE, tuesday)
    dated = sc.Seed(module.seed, time_relative=True)
    assert sc.key_for(dated, _BASE, monday) != sc.key_for(dated, _BASE, tuesday)
    assert sc.key_for(dated, _BASE, monday) != sc.key_for(fixed, _BASE, monday)


def test_the_recipe_id_is_module_and_qualname() -> None:
    assert _SEED.recipe_id == f"{__name__}:_recipe"
    assert sc.seed_template_name(_KEY) == _NAME


# --- the handle ----------------------------------------------------------------------------------


def test_the_handle_round_trips_through_the_comment() -> None:
    note = sc.seed_note("m:r", _KEY, _NOW, _recipe(None))
    parsed = sc.read_note(note)
    assert parsed is not None
    assert parsed["handle"] == {"user": 7, "files": [1, 2, 3], "salt": "ab12"}
    assert (parsed["recipe"], parsed["key"], parsed["built_at"]) == ("m:r", _KEY, _NOW)


@pytest.mark.parametrize(
    "note", [None, "", "not json", json.dumps({"ot_test_clone": 1}), json.dumps([1])]
)
def test_a_comment_that_is_no_seed_note_reads_as_none(note: str | None) -> None:
    assert sc.read_note(note) is None


def test_a_handle_that_is_not_json_fails_the_build_and_leaves_nothing() -> None:
    admin = FakeAdmin()
    with pytest.raises(sc.SeedUnavailableError, match="not JSON"):
        _ensure(admin, [], handle={"user": uuid.uuid4()})
    assert set(admin.dbs) == {_BASE}
    assert admin.locks == []


# --- ensure_seed ---------------------------------------------------------------------------------


def test_a_missing_seed_is_built_from_the_base_then_frozen() -> None:
    admin = FakeAdmin()
    built: list[str] = []

    ready = _ensure(admin, built)

    assert ready == sc.SeedTemplate(_NAME, _recipe(None), built=True)
    assert built == [f"{_NAME}_build"]
    assert admin.dbs[_NAME]["template"] is True and admin.dbs[_NAME]["allowconn"] is False
    assert f"{_NAME}_build" not in admin.dbs
    create = f'CREATE DATABASE "{_NAME}_build" TEMPLATE "{_BASE}" STRATEGY WAL_LOG'
    assert admin.sql.index(sc._LOCK_SQL) < admin.sql.index(create)
    assert admin.locks == []


def test_a_second_module_reuses_the_template_without_the_lock_or_a_build() -> None:
    admin = FakeAdmin()
    built: list[str] = []
    first = _ensure(admin, built)
    admin.sql.clear()

    second = _ensure(admin, built, now=_NOW + 3600)

    assert second == sc.SeedTemplate(first.name, first.handle, built=False)
    assert built == [f"{_NAME}_build"], "built once"
    assert sc._LOCK_SQL not in admin.sql
    assert not any(s.startswith("CREATE DATABASE") for s in admin.sql)


def test_a_seed_older_than_the_limit_is_rebuilt() -> None:
    admin = FakeAdmin()
    admin.add(_NAME, note=_note(_SEED.recipe_id, _KEY, _NOW - 8 * _DAY))
    built: list[str] = []

    assert _ensure(admin, built).built is True
    assert built == [f"{_NAME}_build"]
    note = sc.read_note(admin.dbs[_NAME]["note"])
    assert note is not None and note["built_at"] == _NOW


def test_a_failed_recipe_leaves_no_database_and_releases_the_lock() -> None:
    admin = FakeAdmin()

    def boom(conn: Any) -> dict[str, Any]:
        raise RuntimeError("insert failed")

    with pytest.raises(RuntimeError, match="insert failed"):
        _ensure(admin, [], seed=sc.Seed(boom))
    assert set(admin.dbs) == {_BASE}
    assert admin.locks == []


def test_eviction_drops_stale_keys_old_entries_and_dead_builds_only() -> None:
    admin = FakeAdmin()
    mine, other = _SEED.recipe_id, "test_other:_seed"
    same_recipe_old_key = "ot_seed_aaaaaaaaaaaaaaaa"
    other_young = "ot_seed_bbbbbbbbbbbbbbbb"
    other_old = "ot_seed_cccccccccccccccc"
    unknown = "ot_seed_dddddddddddddddd"
    admin.add(same_recipe_old_key, note=_note(mine, "a" * 64, _NOW - 60))
    admin.add(other_young, note=_note(other, "b" * 64, _NOW - 6 * _DAY))
    admin.add(other_old, note=_note(other, "c" * 64, _NOW - 8 * _DAY))
    admin.add(unknown, note=None)

    def build_note(recipe: str, started: float) -> str:
        return json.dumps({"ot_test_seed_build": 1, "recipe": recipe, "started_at": started})

    admin.add("ot_seed_eeeeeeeeeeeeeeee_build", template=False, note=build_note(mine, _NOW - 60))
    admin.add("ot_seed_ffffffffffffffff_build", template=False, note=build_note(other, _NOW - 60))
    admin.add("ot_seed_9999999999999999_build", template=False, note=build_note(other, _NOW - _DAY))
    admin.add("ot_seed_handmade", template=False)
    admin.add("opentranscribe", template=False)

    _ensure(admin, [])

    assert set(admin.dbs) == {
        _BASE,
        _NAME,
        other_young,
        unknown,
        "ot_seed_ffffffffffffffff_build",
        "ot_seed_handmade",
        "opentranscribe",
    }


# --- deferred foreign keys -----------------------------------------------------------------------


class FakeCatalog:
    """The build database: its foreign keys (``(table, name) -> (definition, valid)``) and the
    tables that hold rows."""

    def __init__(self, fks: dict[tuple[str, str], tuple[str, bool]], rows: dict[str, int]) -> None:
        self.fks = dict(fks)
        self.rows = dict(rows)
        self.sql: list[str] = []
        self.on_add: dict[str, bool] = {}

    def _touching(self, tables: list[str]) -> list[tuple[Any, ...]]:
        out = []
        for (table, name), (definition, valid) in sorted(self.fks.items()):
            referenced = re.search(r"REFERENCES (\S+)\(", definition)
            if table.strip('"') in tables or (referenced and referenced[1].strip('"') in tables):
                out.append((table, name, definition, valid))
        return out

    def execute(self, sql: str, params: Mapping[str, Any] | None = None) -> list[tuple[Any, ...]]:
        self.sql.append(sql)
        p = params or {}
        if sql == sc._MISSING_TABLES_SQL:
            return [(t,) for t in p["t"] if t not in self.rows]
        if sql == sc._FOREIGN_KEYS_SQL:
            return self._touching(p["t"])
        if sql == sc._TABLES_SQL:
            return [(t,) for t in sorted(self.rows)]
        if m := re.fullmatch(r"SELECT EXISTS \(SELECT 1 FROM (\S+)\)", sql):
            return [(self.rows[m[1]] > 0,)]
        if m := re.fullmatch(r"ALTER TABLE (\S+) DROP CONSTRAINT (\S+)", sql):
            del self.fks[(m[1], m[2])]
            return []
        if m := re.fullmatch(r"ALTER TABLE (\S+) ADD CONSTRAINT (\S+) (.+)", sql):
            self.fks[(m[1], m[2])] = (m[3], self.on_add.get(m[2], True))
            return []
        if sql.startswith("VACUUM (ANALYZE) "):
            return []
        raise AssertionError(f"unexpected statement: {sql}")


_FKS = {
    ("speaker", "speaker_media_file_id_fkey"): (
        "FOREIGN KEY (media_file_id) REFERENCES media_file(id) ON DELETE CASCADE",
        True,
    ),
    ("speaker", "speaker_user_id_fkey"): ('FOREIGN KEY (user_id) REFERENCES "user"(id)', True),
    ("voiceprint_upgrade_item", "fk_item_speaker"): (
        "FOREIGN KEY (speaker_id) REFERENCES speaker(id) ON DELETE CASCADE",
        True,
    ),
    ("media_file", "media_file_user_id_fkey"): (
        'FOREIGN KEY (user_id) REFERENCES "user"(id)',
        True,
    ),
}
_ROWS = {'"user"': 1, "media_file": 3, "speaker": 30, "voiceprint_upgrade_item": 0, "tag": 0}


def test_both_directions_are_dropped_and_come_back_with_the_same_names() -> None:
    catalog = FakeCatalog(_FKS, _ROWS)

    saved = sc.drop_foreign_keys(catalog, ("speaker",))

    assert {fk.name for fk in saved} == {
        "speaker_media_file_id_fkey",
        "speaker_user_id_fkey",
        "fk_item_speaker",  # the referencing side: voiceprint_upgrade_item -> speaker
    }
    assert set(catalog.fks) == {("media_file", "media_file_user_id_fkey")}
    sc.restore_foreign_keys(catalog, saved, ("speaker",))
    assert catalog.fks == _FKS
    adds = [s for s in catalog.sql if " ADD CONSTRAINT " in s]
    assert all(" NOT VALID" not in s for s in adds), "a plain ADD CONSTRAINT checks every row"


def test_a_foreign_key_that_does_not_come_back_valid_fails_the_build() -> None:
    catalog = FakeCatalog(_FKS, _ROWS)
    saved = sc.drop_foreign_keys(catalog, ("speaker",))
    catalog.on_add["fk_item_speaker"] = False

    with pytest.raises(sc.SeedUnavailableError, match=r"not valid \['fk_item_speaker'\]"):
        sc.restore_foreign_keys(catalog, saved, ("speaker",))


def test_a_foreign_key_the_recipe_added_fails_the_build() -> None:
    """The set must come back exactly: a recipe that changes the schema is not a seed."""
    catalog = FakeCatalog(_FKS, _ROWS)
    saved = sc.drop_foreign_keys(catalog, ("speaker",))
    catalog.fks[("speaker", "fk_speaker_tag")] = ("FOREIGN KEY (tag_id) REFERENCES tag(id)", True)

    with pytest.raises(sc.SeedUnavailableError, match=r"extra \['fk_speaker_tag'\]"):
        sc.restore_foreign_keys(catalog, saved, ("speaker",))


def test_a_not_valid_foreign_key_is_refused_before_anything_is_dropped() -> None:
    fks = dict(_FKS)
    fks[("speaker", "speaker_user_id_fkey")] = (fks[("speaker", "speaker_user_id_fkey")][0], False)
    catalog = FakeCatalog(fks, _ROWS)

    with pytest.raises(sc.SeedUnavailableError, match="NOT VALID in the template"):
        sc.drop_foreign_keys(catalog, ("speaker",))
    assert catalog.fks == fks


def test_an_unknown_table_is_refused() -> None:
    catalog = FakeCatalog(_FKS, _ROWS)
    with pytest.raises(sc.SeedUnavailableError, match=r"no such table: \['speakers'\]"):
        sc.drop_foreign_keys(catalog, ("speakers",))


def test_only_tables_holding_rows_are_vacuumed_and_analysed() -> None:
    catalog = FakeCatalog(_FKS, _ROWS)

    assert sc.vacuum_analyze_loaded(catalog) == ['"user"', "media_file", "speaker"]
    assert catalog.sql[-1] == 'VACUUM (ANALYZE) "user", media_file, speaker'


class _Result:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows
        self.returns_rows = True

    def __iter__(self):
        return iter(self.rows)


class FakeConnection:
    """What ``ConnectionAdmin`` needs of a SQLAlchemy connection, over a ``FakeCatalog``."""

    invalidated = False

    def __init__(self, catalog: FakeCatalog) -> None:
        self.catalog = catalog

    def exec_driver_sql(self, sql: str, params: Mapping[str, Any] | None = None) -> _Result:
        return _Result(self.catalog.execute(sql, params))


def test_run_recipe_defers_loads_restores_then_analyses() -> None:
    catalog = FakeCatalog(_FKS, {**_ROWS, "speaker": 0})

    def recipe(conn: Any) -> dict[str, Any]:
        assert ("speaker", "speaker_user_id_fkey") not in catalog.fks, "deferred during the load"
        catalog.sql.append("<recipe>")
        catalog.rows["speaker"] = 30
        return {"speakers": 30}

    conn = cast("Connection", FakeConnection(catalog))
    handle = sc.run_recipe(conn, sc.Seed(recipe, defer_foreign_keys=("speaker",)))

    assert handle == {"speakers": 30}
    assert catalog.fks == _FKS
    order = catalog.sql
    last_drop = max(i for i, s in enumerate(order) if " DROP CONSTRAINT " in s)
    first_add = min(i for i, s in enumerate(order) if " ADD CONSTRAINT " in s)
    assert last_drop < order.index("<recipe>") < first_add
    assert order[-1] == 'VACUUM (ANALYZE) "user", media_file, speaker'


def test_a_plan_module_seed_is_the_class_seeded_db_checks(request: pytest.FixtureRequest) -> None:
    # Wave Dec-13: conftest loaded the plugin as `fixtures.seed_cache` while plan_worlds imported
    # Seed from `tests.fixtures.seed_cache`; two Seed classes, so `seeded_db` refused every module
    # (109 setup errors) although each declared `PLAN_SEED = LIBRARY_SEED`.
    import plan_worlds

    loaded = [
        plugin
        for plugin in request.config.pluginmanager.get_plugins()
        if isinstance(plugin, ModuleType) and Path(plugin.__file__ or "").name == "seed_cache.py"
    ]
    assert loaded == [sc], "the plugin seeded_db runs from is the module plan tests import"
    assert isinstance(plan_worlds.LIBRARY_SEED, sc.Seed)


def test_importing_it_as_fixtures_seed_cache_is_refused() -> None:
    with pytest.raises(ImportError, match="import this module as `tests.fixtures.seed_cache`"):
        importlib.import_module("fixtures.seed_cache")


class _Item:
    """The two attributes ``seed_group`` reads from a collected test."""

    def __init__(self, module: Any, groups: tuple[str, ...] = ()) -> None:
        self.module = module
        self._groups = [pytest.mark.xdist_group(g).mark for g in groups]

    def iter_markers(self, name: str) -> Any:
        return iter(self._groups if name == "xdist_group" else [])


def test_a_seeded_module_runs_on_one_worker_and_others_are_left_alone() -> None:
    # Wave W0 run 3: the tests of one library-world module ran on up to ten workers, each made its
    # own 392 MB copy at once, and 40 setups hit the 300 s timeout inside CREATE DATABASE.
    seeded = SimpleNamespace(__name__="tests.unit.test_x_query_plans", PLAN_SEED=sc.Seed(_recipe))
    plain = ModuleType("tests.unit.test_plain")
    lookalike = SimpleNamespace(__name__="tests.unit.test_lookalike", PLAN_SEED=object())

    assert sc.seed_group(_Item(seeded)) == "plan_seed:tests.unit.test_x_query_plans"
    assert sc.seed_group(_Item(plain)) is None
    assert sc.seed_group(_Item(lookalike)) is None
    assert sc.seed_group(_Item(seeded, ("auth_config",))) is None, "an explicit group wins"


def test_the_collected_plan_modules_carry_their_group(request: pytest.FixtureRequest) -> None:
    # The hook must run before xdist turns the markers into node-id suffixes (tryfirst), and on
    # this very collection: a plan module collected alongside this test is grouped.
    hook = sc.pytest_collection_modifyitems
    assert getattr(hook, "pytest_impl", {}).get("tryfirst") is True
    assert sc.seed_group(request.node) is None, "this module declares no seed"
