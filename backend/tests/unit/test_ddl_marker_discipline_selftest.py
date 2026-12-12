"""Guard the guard: every ``_executes_ddl`` rule needs a must-fire and a must-clean case.

``test_ddl_marker_discipline.py`` decides which tests need ``@pytest.mark.ddl_exclusive``.
A rule in it that matches *nothing* reports zero findings, which is indistinguishable from
a clean suite — the failure mode that hid two dead detectors in each of the test auditors
(issue #431), and the one that let
``test_v381_migration_consistency.py::test_rerunning_the_upgrade_is_a_no_op`` execute
``ALTER TABLE "user" ADD COLUMN`` twice with no marker: the scanner resolved a DDL string
from a literal, an f-string and a local ``ast.Name``, but not from an ``ast.Attribute``
(``module.UPGRADE_SQL``), so the SQL was in ``alembic/versions/`` where nothing looked.

The cases below are written against the REAL revisions rather than invented SQL, so they
also pin the facts the marking decisions rest on: v381's ``UPGRADE_SQL`` is DDL, and
v379's ``RENAME_SQL`` / v377's ``RETIRED_AUTH_CONFIG_KEYS_SQL`` are not. Flagging those two
would force a marker onto a pure-DML test and buy back the stop-the-world barrier this
whole mechanism exists to remove.
"""

from __future__ import annotations

import ast
import textwrap

from tests.unit import test_ddl_marker_discipline as discipline
from tests.unit.test_ddl_marker_discipline import _any_revision_ddl_constants
from tests.unit.test_ddl_marker_discipline import _ddl_attributes
from tests.unit.test_ddl_marker_discipline import _ddl_constants
from tests.unit.test_ddl_marker_discipline import _executes_ddl
from tests.unit.test_ddl_marker_discipline import _revision_ddl_constants


def _scan(source: str) -> bool:
    """True when the scanner says ANY test in this synthetic module executes DDL.

    ``any`` rather than the first match: a case that carries two tests (one source-text
    assertion, one injection payload) has to be clean for *both*, or the second is
    unexamined and the must-stay-clean claim is only half made.
    """
    tree = ast.parse(textwrap.dedent(source))
    consts, attrs = _ddl_constants(tree), _ddl_attributes(tree)
    return any(
        _executes_ddl(node, consts, attrs)
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
    )


#: The shape that got through: DDL resolved off a revision module's constant.
_ATTRIBUTE_DDL = """
    REVISION = "v381_approval_state"

    def test_rerunning_the_upgrade_is_a_no_op(db_session):
        conn = db_session.connection()
        conn.execute(text(module.UPGRADE_SQL))
        conn.execute(text(module.CONSTRAINT_SQL))
"""

#: Same shape, DML payload. v379 is a pure data migration — its ``RENAME_SQL`` is UPDATE
#: and DELETE only.
_ATTRIBUTE_DML = """
    REVISION = "v379_rename_keycloak_config_to_oidc"

    def test_rerunning_the_rename_is_a_no_op(db_session):
        conn = db_session.connection()
        conn.execute(text(module.RENAME_SQL))
"""

#: v377's retired-keys statement is a guarded DELETE, executed the same way.
_ATTRIBUTE_DELETE = """
    REVISION = "v377_harden_user_auth_invariants"

    def test_retired_pki_config_keys_are_deleted(db_session):
        conn = db_session.connection()
        conn.execute(text(module.RETIRED_AUTH_CONFIG_KEYS_SQL))
"""

#: A revision replayed through its own entry point puts no SQL in the test file at all.
_ENTRYPOINT_CALL = """
    REVISION = "v386_add_tag_share"

    def test_the_downgrade_actually_runs(db_session):
        with _alembic_operations(db_session.connection()):
            module.downgrade()
"""

#: Source-text assertions and injection payloads mention DDL without running any.
_MENTIONS_ONLY = """
    def test_the_migration_is_idempotent():
        assert "CREATE TABLE IF NOT EXISTS tag_share" in source

    def test_search_rejects_an_injection_payload(client):
        response = client.get("/api/search", params={"q": "'; DROP TABLE media_file; --"})
        assert response.status_code == 422
"""


def test_ddl_on_a_revision_attribute_is_detected() -> None:
    """MUST FIRE. This is the blind spot; if it stops firing, v381 goes unmarked again."""
    assert _scan(_ATTRIBUTE_DDL) is True


def test_a_dml_revision_attribute_is_not_detected() -> None:
    """MUST STAY CLEAN. Marking v379's UPDATE replay would add a barrier protecting nothing."""
    assert _scan(_ATTRIBUTE_DML) is False


def test_a_delete_revision_attribute_is_not_detected() -> None:
    """MUST STAY CLEAN. ``_SQL`` in the name is not evidence of DDL — the value decides."""
    assert _scan(_ATTRIBUTE_DELETE) is False


def test_calling_a_revision_entrypoint_is_detected() -> None:
    """MUST FIRE. ``module.downgrade()`` runs every DROP in the revision (issue #431)."""
    assert _scan(_ENTRYPOINT_CALL) is True


def test_ddl_only_mentioned_in_a_string_is_not_detected() -> None:
    """MUST STAY CLEAN. The over-marking half of the guard depends on this staying false."""
    assert _scan(_MENTIONS_ONLY) is False


def test_the_local_constant_rule_still_fires() -> None:
    """MUST FIRE. ``_GUARD_SQL``-style constants (test_uuid7_migration_guard.py)."""
    assert (
        _scan("""
        _GUARD_SQL = "ALTER TABLE media_file ALTER COLUMN uuid TYPE uuid USING uuid::uuid"

        def test_guard(db_session):
            db_session.connection().execute(text(_GUARD_SQL))
    """)
        is True
    )


def test_the_temp_table_exemption_still_holds() -> None:
    """MUST STAY CLEAN. ``pg_temp_*`` is session-private, so it needs no isolation."""
    assert (
        _scan("""
        def test_scratch(db_session):
            db_session.connection().execute(text("CREATE TEMP TABLE scratch (a int)"))
    """)
        is False
    )


def test_revision_resolution_reads_the_named_revision_only() -> None:
    """``UPGRADE_SQL`` exists in more than one revision, with different contents.

    Resolving the attribute against every revision at once would let v380's DDL decide
    v379's verdict. The ``REVISION`` constant is what keeps the lookup exact.
    """
    assert "UPGRADE_SQL" in _revision_ddl_constants("v381_approval_state")
    assert _revision_ddl_constants("v379_rename_keycloak_config_to_oidc") == frozenset()


def test_the_fallback_union_is_not_empty() -> None:
    """A suite naming no revision falls back to the union — which must resolve something.

    An empty union would silently turn the attribute rule off for every such suite while
    still reading as an implemented safety net.
    """
    assert "UPGRADE_SQL" in _any_revision_ddl_constants()


def test_the_format_template_shape_resolves() -> None:
    """v381's ``CONSTRAINT_SQL`` is ``_CONSTRAINT_TEMPLATE.format(...)``, not a literal.

    Its ``ALTER TABLE … ADD CONSTRAINT`` / ``CREATE INDEX`` is only visible if the resolver
    follows the ``.format`` call back to the template.
    """
    assert "CONSTRAINT_SQL" in _revision_ddl_constants("v381_approval_state")


def _fake_revision(tmp_path, monkeypatch, source: str) -> frozenset[str]:
    """Resolve a synthetic revision, bypassing the per-revision cache."""
    (tmp_path / "v900_synthetic.py").write_text(textwrap.dedent(source))
    monkeypatch.setattr(discipline, "_VERSIONS_DIR", tmp_path)
    return discipline._revision_ddl_constants.__wrapped__("v900_synthetic")


def test_the_builder_function_shape_resolves() -> None:
    """MUST FIRE. v448's ``build_upgrade_sql(lock_timeout)`` returns an f-string of DDL.

    The lock tests call it directly and replay ``UPGRADE_SQL = build_upgrade_sql()``; neither
    is a literal, so before the builder rule they were reported as tests that never run DDL
    and the over-marking guard demanded the marker be removed from tests that do.
    """
    resolved = _revision_ddl_constants("v448_task_one_active_row_per_file_step")
    assert {"build_upgrade_sql", "UPGRADE_SQL"} <= resolved


def test_a_test_replaying_a_builder_is_detected() -> None:
    """MUST FIRE, end to end through ``_executes_ddl`` on the shape v448's tests use."""
    assert (
        _scan("""
        REVISION = "v448_task_one_active_row_per_file_step"

        def test_a_conflicting_lock_fails_fast(db_session):
            db_session.connection().execute(text(_module().build_upgrade_sql("300ms")))
    """)
        is True
    )


def test_create_unique_index_is_ddl() -> None:
    """MUST FIRE. ``CREATE UNIQUE INDEX`` blocks writers exactly as ``CREATE INDEX`` does."""
    assert (
        _scan("""
        def test_index(db_session):
            db_session.connection().execute(text("CREATE UNIQUE INDEX ix ON t (a)"))
    """)
        is True
    )


def test_a_builder_that_returns_dml_is_not_detected(tmp_path, monkeypatch) -> None:
    """MUST STAY CLEAN. A builder, or a constant bound to one, is not DDL by being a builder."""
    resolved = _fake_revision(
        tmp_path,
        monkeypatch,
        """
        def build_upgrade_sql(days: int = 3) -> str:
            return f"UPDATE task SET status = 'failed' WHERE age > {days}"

        UPGRADE_SQL = build_upgrade_sql()
        """,
    )
    assert resolved == frozenset()


def test_a_builder_that_returns_ddl_is_detected(tmp_path, monkeypatch) -> None:
    """MUST FIRE. The control for the case above: only the statement kind differs."""
    resolved = _fake_revision(
        tmp_path,
        monkeypatch,
        """
        def build_upgrade_sql(days: int = 3) -> str:
            return f"CREATE UNIQUE INDEX IF NOT EXISTS ix ON task (a) WHERE age > {days}"

        UPGRADE_SQL = build_upgrade_sql()
        """,
    )
    assert resolved == {"build_upgrade_sql", "UPGRADE_SQL"}


def test_trigger_ddl_is_ddl() -> None:
    """MUST FIRE. ``DROP TRIGGER`` takes ACCESS EXCLUSIVE on its table."""
    assert (
        _scan("""
        def test_trigger(db_session):
            db_session.connection().execute(text("DROP TRIGGER IF EXISTS trg ON audit_log"))
    """)
        is True
    )


def test_a_constant_composed_of_builders_and_other_constants_is_detected(
    tmp_path, monkeypatch
) -> None:
    """MUST FIRE. v457's ``"".join(builder(...) for ...)`` and v453's ``A + B + builder()``.

    Neither has a builder call at its root, so a root-only check read both as plain constants.
    """
    resolved = _fake_revision(
        tmp_path,
        monkeypatch,
        """
        def _guard(table: str) -> str:
            return f"CREATE TRIGGER trg_{table} BEFORE UPDATE ON {table} EXECUTE FUNCTION f()"

        JOINED_SQL = "".join(_guard(t) for t in ("a", "b"))
        SUMMED_SQL = "SELECT 1;" + _guard("a")
        PLAIN_SQL = "".join(str(i) for i in (1, 2))
        """,
    )
    assert {"JOINED_SQL", "SUMMED_SQL"} <= resolved
    assert "PLAIN_SQL" not in resolved


def test_only_the_fixture_that_runs_ddl_is_a_ddl_fixture() -> None:
    """MUST FIRE for ``bare`` and MUST STAY CLEAN for ``seeded``: only the statement differs."""
    tree = ast.parse(
        textwrap.dedent("""
        import pytest

        @pytest.fixture
        def bare(db_session):
            db_session.connection().execute(text("DROP INDEX IF EXISTS ix"))

        @pytest.fixture
        def seeded(db_session):
            db_session.connection().execute(text("SELECT 1"))
    """)
    )
    assert discipline._ddl_fixtures(tree, set(), frozenset()) == {"bare"}


_SQLITE_FIXTURE_MODULE = """
    import pytest
    from sqlalchemy import create_engine

    @pytest.fixture
    def engine():
        engine = create_engine("sqlite://")
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE organization (id INTEGER PRIMARY KEY)"))
        yield engine
"""


def test_ddl_on_a_private_sqlite_engine_is_exempt() -> None:
    """MUST STAY CLEAN. An in-memory SQLite database is invisible to every other worker."""
    tree = ast.parse(textwrap.dedent(_SQLITE_FIXTURE_MODULE))
    assert discipline._only_private_sqlite(tree) is True
    # Control: the DDL itself is still recognised; only the database makes it harmless.
    assert discipline._ddl_fixtures(tree, set(), frozenset()) == {"engine"}


def test_a_module_that_also_builds_a_postgres_engine_is_not_exempt() -> None:
    """MUST FIRE. One non-SQLite engine reaches the shared database."""
    source = (
        _SQLITE_FIXTURE_MODULE
        + """
    def test_other():
        create_engine(settings.DATABASE_URL)
"""
    )
    assert discipline._only_private_sqlite(ast.parse(textwrap.dedent(source))) is False


def test_a_module_that_also_takes_db_session_is_not_exempt() -> None:
    """MUST FIRE. A test holding ``db_session`` is on the shared Postgres whatever else it builds."""
    source = (
        _SQLITE_FIXTURE_MODULE
        + """
    def test_other(db_session):
        db_session.connection().execute(text("DROP TABLE organization"))
"""
    )
    assert discipline._only_private_sqlite(ast.parse(textwrap.dedent(source))) is False


def test_a_module_with_no_engine_is_not_exempt() -> None:
    """MUST FIRE. No SQLite engine at all means there is nothing private to exempt."""
    source = """
    def test_guard(conn):
        conn.execute(text("ALTER TABLE media_file ADD COLUMN x int"))
"""
    assert discipline._only_private_sqlite(ast.parse(textwrap.dedent(source))) is False


_PRIVATE_POSTGRES_FIXTURE = """
    import pytest

    @pytest.fixture
    def source():
        name = f"snapt_{uuid.uuid4().hex[:8]}"
        admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{name}"'))
        setup = create_engine(admin.url.set(database=name))
        with setup.begin() as conn:
            conn.execute(text("CREATE TABLE t (n int)"))
        yield setup
"""

#: The same fixture, plus DDL on the ADMIN connection, which reuses the name ``conn``.
_PRIVATE_POSTGRES_AND_SHARED_DDL = """
    import pytest

    @pytest.fixture
    def source():
        name = f"snapt_{uuid.uuid4().hex[:8]}"
        admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{name}"'))
            conn.execute(text("ALTER TABLE media_file ADD COLUMN x int"))
        setup = create_engine(admin.url.set(database=name))
        with setup.begin() as conn:
            conn.execute(text("CREATE TABLE t (n int)"))
        yield setup
"""

#: An engine on ``database=name`` where nothing created ``name``: an existing database.
_NAMED_BUT_NOT_CREATED = """
    import pytest

    @pytest.fixture
    def source():
        name = "opentranscribe"
        setup = create_engine(url.set(database=name))
        with setup.begin() as conn:
            conn.execute(text("CREATE TABLE t (n int)"))
        yield setup
"""


def _ddl_fixture_names(source: str) -> set[str]:
    return discipline._ddl_fixtures(ast.parse(textwrap.dedent(source)), set(), frozenset())


def test_ddl_on_a_postgres_database_the_fixture_created_is_exempt() -> None:
    """MUST STAY CLEAN. Nobody else can see a database until the fixture hands it out."""
    assert _ddl_fixture_names(_PRIVATE_POSTGRES_FIXTURE) == set()


def test_ddl_on_the_admin_connection_beside_a_private_database_is_detected() -> None:
    """MUST FIRE. The same ``conn`` name on the shared engine is not the private database."""
    assert _ddl_fixture_names(_PRIVATE_POSTGRES_AND_SHARED_DDL) == {"source"}


def test_ddl_on_an_engine_for_a_database_nobody_created_is_detected() -> None:
    """MUST FIRE. ``database=name`` alone proves nothing without the fixture creating it."""
    assert _ddl_fixture_names(_NAMED_BUT_NOT_CREATED) == {"source"}


# --- DDL in a per-module clone (``ddl_session`` / ``ddl_engine``) --------------------------------


def _findings(source: str) -> discipline.Findings:
    return discipline._classify(ast.parse(textwrap.dedent(source)), "planted.py")


_CLONE_DDL = """
    import pytest

    @pytest.mark.ddl_exclusive
    def test_detection_stamps_lower_without_the_column(ddl_session):
        conn = ddl_session.connection()
        conn.execute(text('ALTER TABLE "user" DROP COLUMN x'))
"""


def test_the_marker_on_clone_ddl_is_flagged() -> None:
    """MUST FIRE. The clone is the test's own database; the marker drains everyone for nothing."""
    found = _findings(_CLONE_DDL)
    assert found.marked_in_clone == ["planted.py::test_detection_stamps_lower_without_the_column"]
    assert found.over_marked == [] and found.unmarked == [] and found.unprotected == []


def test_clone_ddl_without_the_marker_is_clean() -> None:
    """MUST STAY CLEAN. A clone-only test is neither unmarked nor unprotected."""
    assert _findings(_CLONE_DDL.replace("    @pytest.mark.ddl_exclusive\n", "")) == (
        discipline.Findings([], [], [], [])
    )


def test_ddl_on_db_session_beside_a_clone_still_needs_the_marker() -> None:
    """MUST FIRE. Holding a clone does not move the DDL sent on the shared connection."""
    found = _findings("""
        def test_mixed(ddl_session, db_session):
            ddl_session.execute(text("SELECT 1"))
            db_session.connection().execute(text("DROP TABLE scim_token CASCADE"))
    """)
    assert found.unmarked == ["planted.py::test_mixed"]


def test_ddl_only_on_the_clone_beside_a_shared_read_is_clean() -> None:
    """MUST STAY CLEAN. The isolation test's shape: DDL in the clone, a read in the shared DB."""
    found = _findings("""
        def test_isolated(ddl_session, ddl_engine, db_session):
            clone = ddl_session.connection()
            clone.execute(text("DROP TABLE scim_token CASCADE"))
            with ddl_engine.begin() as other:
                other.execute(text("CREATE INDEX ix ON t (n)"))
            db_session.execute(text("SELECT to_regclass('scim_token')"))
    """)
    assert found == discipline.Findings([], [], [], [])


def test_a_fixture_that_runs_ddl_in_the_clone_is_a_clone_fixture() -> None:
    """MUST FIRE for the clone set and STAY CLEAN for the shared one (v456's ``bare``)."""
    source = """
        import pytest

        @pytest.fixture
        def bare(ddl_session):
            ddl_session.connection().execute(text("DROP INDEX IF EXISTS ix"))

        @pytest.mark.ddl_exclusive
        def test_upgrade(ddl_session, bare):
            assert bare
    """
    tree = ast.parse(textwrap.dedent(source))
    assert discipline._clone_ddl_fixtures(tree, set(), frozenset()) == {"bare"}
    assert discipline._ddl_fixtures(tree, set(), frozenset()) == set()
    assert _findings(source).marked_in_clone == ["planted.py::test_upgrade"]


def test_a_marker_with_no_ddl_anywhere_is_still_over_marked() -> None:
    """MUST FIRE in the old category: a clone fixture with no DDL is just a read."""
    found = _findings("""
        import pytest

        @pytest.mark.ddl_exclusive
        def test_read(ddl_session):
            ddl_session.execute(text("SELECT 1"))
    """)
    assert found.over_marked == ["planted.py::test_read"] and found.marked_in_clone == []


# --- DDL in a seeded copy (``seed_session``) ---------------------------------------------------


_SEED_DDL = """
    import pytest

    @pytest.mark.ddl_exclusive
    def test_plan_with_a_dropped_index(seed_session, seed_handle):
        conn = seed_session.connection()
        conn.execute(text("DROP INDEX ix_speaker_machine_identity_media_file"))
"""


def test_the_marker_on_seeded_copy_ddl_is_flagged() -> None:
    """MUST FIRE. ``seed_session`` is the module's own copy of its seed, like ``ddl_session``."""
    found = _findings(_SEED_DDL)
    assert found.marked_in_clone == ["planted.py::test_plan_with_a_dropped_index"]
    assert found.over_marked == [] and found.unmarked == [] and found.unprotected == []


def test_seeded_copy_ddl_without_the_marker_is_clean() -> None:
    """MUST STAY CLEAN. DDL on the seeded copy is neither unmarked nor unprotected."""
    assert _findings(_SEED_DDL.replace("    @pytest.mark.ddl_exclusive\n", "")) == (
        discipline.Findings([], [], [], [])
    )


def test_ddl_on_db_session_beside_a_seeded_copy_still_needs_the_marker() -> None:
    """MUST FIRE. Holding a seeded copy does not move DDL sent on the shared connection."""
    found = _findings("""
        def test_mixed(seed_session, db_session):
            seed_session.execute(text("SELECT 1"))
            db_session.connection().execute(text("DROP TABLE scim_token CASCADE"))
    """)
    assert found.unmarked == ["planted.py::test_mixed"]
