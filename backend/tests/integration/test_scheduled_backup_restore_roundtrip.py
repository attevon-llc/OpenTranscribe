"""End-to-end proof for the scheduled/S3 `-Fc` backup's restore path (issue #600).

``backend/app/services/backup/backup_service.run_pg_dump`` runs ``pg_dump --format=custom`` for
the in-app scheduled/S3 backup feature. Before this fix, ``pg_restore`` — the only tool
that reads that format — appeared nowhere in this repo: ``./opentr.sh restore`` sniffed
the file's ``PGDMP`` magic bytes and printed a hint command that was itself corrupting
(fixing its missing stdin redirect reproduces #599's exact silent-corruption bug). The fix
adds a real ``pg_restore``-based replay branch to the same ``restore_database`` function,
reusing #599's confirm / safety-dump / drop-recreate / verify machinery.

**Design constraint that shapes this file**: ``pg_dump``/``pg_restore`` are not installed
on this host (measured — this repo's Python venv has no PostgreSQL client tools), so a
test cannot call ``run_pg_dump`` in-process against a published port. Two-tier design:

- **Tier 1 — the trustworthy-evidence test** (``test_the_real_run_pg_dump_artifact_...``)
  runs the ACTUAL ``backup_service.run_pg_dump`` inside a container built from
  ``opentranscribe-backend:latest``, with this checkout's ``backend/`` bind-mounted over
  the image's ``/app`` (so it runs the exact source this branch ships, using the image's
  installed ``pg_dump``/``gpg``/Python environment), against a throwaway Postgres server
  on a private docker network. This is the test the issue asks for: a real artifact from
  the real code path, actually restored, data compared exactly. Skips — naming the build
  command, never silently — if the image isn't present locally.
- **Tier 2 — the cheap tests** produce their artifact with ``docker exec <pg> pg_dump
  --format=custom --no-owner --no-acl -U <user> <dbname>`` — the SAME format flags
  ``run_pg_dump`` passes (only the connection form differs: a positional ``-U``/dbname
  pair run locally inside the container via peer trust, vs. ``run_pg_dump``'s
  ``--dbname <url>``), avoiding a container spawn per test. This is legitimate ONLY
  because ``test_backup_restore_format_contract.py``'s
  ``test_run_pg_dump_still_produces_custom_format`` and Tier 1 together pin that the two
  producers write the identical format — without that pin this would be exactly the
  "fabricated dump" shortcut issue #600 warns against.

Safety posture, matching #599's: ``uuid4``-suffixed container/network names; the Postgres
image tag parsed from ``docker-compose.yml``, never hardcoded; Tier 2's ``pg_container``
runs with ``--network none`` (cannot reach anything, including the live stack); Tier 1's
network is a dedicated bridge with NO published ports, so the throwaway backend container
can reach only the throwaway Postgres container, never a compose service name. Every
container/network is removed in a ``finally``. The live dev stack and its database are
never written to.

Run directly: ``cd backend && PYTHONPATH=. pytest -m integration
tests/integration/test_scheduled_backup_restore_roundtrip.py -v``
"""

from __future__ import annotations

import functools
import importlib.util
import shutil
import subprocess
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.fixtures.docker_ops import TEST_ARTIFACT_LABEL
from tests.fixtures.docker_ops import no_compose_identity
from tests.integration import throwaway_pg

# These four have NO canonical home: they are ordinary test helpers that live in the sibling
# suite, and ``throwaway_pg.py`` belongs to another lane, so relocating them is not this
# change's to make. They are imported rather than re-implemented — a second copy of "seed a
# database and read its media_file rows" is how two suites start asserting on subtly
# different fixtures. This is the one import line to follow if they ever move.
from tests.integration.test_opentr_restore_roundtrip import _call_common_fn
from tests.integration.test_opentr_restore_roundtrip import _create_db
from tests.integration.test_opentr_restore_roundtrip import _media_filenames
from tests.integration.test_opentr_restore_roundtrip import _query

# ⚠️ These four USED to come from ``test_opentr_restore_roundtrip`` too, where they were mere
# ALIASES of the ``throwaway_pg`` originals. That coupling is exactly how a previous attempt at
# this speed work deleted a helper from that module and made **6 tests silently vanish** from
# the gate's selection: a cross-TEST-MODULE import is invisible to whoever is editing the
# module being imported FROM. Depend on the canonical home instead — ``throwaway_pg`` has no
# ``test_`` prefix precisely because being imported is its job.
_run = throwaway_pg.run
_DB_USER = throwaway_pg.DB_USER
_postgres_image_tag = throwaway_pg.postgres_image_tag
_wait_ready = throwaway_pg.wait_ready

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(shutil.which("docker") is None, reason="docker CLI not available"),
]

_REPO_ROOT = Path(__file__).resolve().parents[3]
_BACKEND_IMAGE = "opentranscribe-backend:latest"
#: Dotted path the backend-image container imports; ``test_the_backup_service_module_exists`` pins it.
_BACKUP_SERVICE = "app.services.backup.backup_service"
_BACKEND_IMAGE_SKIP_REASON = (
    f"{_BACKEND_IMAGE} not found locally — build it first with './opentr.sh build' or "
    "'./opentr.sh start dev --build', then re-run this test. A silent skip here would be "
    "indistinguishable from a passing round-trip, so this is a named skip, not a bare one."
)

_SEED_SQL = """
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE TABLE alembic_version (version_num varchar(32) NOT NULL PRIMARY KEY);
INSERT INTO alembic_version VALUES ('v0392_seed');
CREATE TABLE media_file (id uuid PRIMARY KEY DEFAULT uuid_generate_v4(), filename text NOT NULL);
INSERT INTO media_file (filename) VALUES ('a.wav'), ('b.wav'), ('c.wav');
"""

# Same shape #599's roundtrip test uses: a later migration (speaker_persona) plus a data
# change made after the backup — the exact drift shape issue #600 measured.
_DRIFT_SQL = """
DELETE FROM media_file WHERE filename = 'b.wav';
INSERT INTO media_file (filename) VALUES ('post_backup.wav');
CREATE TABLE speaker_persona (id uuid PRIMARY KEY DEFAULT uuid_generate_v4(), name text);
UPDATE alembic_version SET version_num = 'v0400_later';
"""


def _exec_sql(container: str, dbname: str, sql: str) -> None:
    result = _run(
        [
            "docker",
            "exec",
            "-i",
            container,
            "psql",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            _DB_USER,
            dbname,
        ],
        stdin_text=sql,
    )
    assert result.returncode == 0, f"seed/drift SQL failed: {result.stderr}"


def _seed(container: str, dbname: str) -> None:
    _create_db(container, dbname)
    _exec_sql(container, dbname, _SEED_SQL)


def _drift(container: str, dbname: str) -> None:
    _exec_sql(container, dbname, _DRIFT_SQL)


@functools.cache
def _backend_image_available() -> bool:
    return _run(["docker", "image", "inspect", _BACKEND_IMAGE]).returncode == 0


@functools.cache
def _backend_image_has_gpg() -> bool:
    """False for the CURRENT opentranscribe-backend:latest — see issue #604.

    Measured while building this file: backend_service.run_pg_dump shells out to `gpg` when
    `backup.encrypt` is on, but Dockerfile.prod installs `postgresql-client` (pg_dump/pg_restore)
    and never `gnupg` — so `gpg` is not on PATH in the real production image, and a real
    encrypted scheduled backup fails with `FileNotFoundError: gpg` in production today. That is
    a genuine, separate, already-filed bug (#604), not a gap in this test: skip citing it rather
    than either faking an environment gpg wouldn't have, or silently omitting encrypted coverage.
    """
    if not _backend_image_available():
        return False
    return (
        _run(
            [
                "docker",
                "run",
                "--rm",
                "--name",
                f"ot-restore600-gpgprobe-{uuid.uuid4().hex[:12]}",
                "--label",
                TEST_ARTIFACT_LABEL,
                *no_compose_identity(_BACKEND_IMAGE),
                "--entrypoint",
                "gpg",
                _BACKEND_IMAGE,
                "--version",
            ]
        ).returncode
        == 0
    )


_GPG_SKIP_REASON = (
    f"{_BACKEND_IMAGE} does not have gpg on PATH (issue #604 — Dockerfile.prod installs "
    "postgresql-client but never gnupg, so backup.encrypt fails in production today). Rebuild "
    "the image after #604 lands, then re-run this test."
)

# ⚠️ THE TWO PROBES ABOVE ARE REFERENCED BY THE `skipif` MARKS BELOW AS *STRINGS*, DELIBERATELY.
#
# `pytest.mark.skipif(not _backend_image_has_gpg(), ...)` evaluates the call while the decorator
# line is executing — i.e. at MODULE IMPORT, which is COLLECTION. Every pytest process imports
# every test module, so that shape started a container from the 9.6 GB
# `opentranscribe-backend:latest` image once per process, before a single test ran — including in
# the fast suite, which deselects this whole file via `pytest.mark.integration` and never runs any
# of it. Profiled with cProfile over `pytest tests/ --collect-only -n0`, this one call was
# **48.9 s of a 88 s collection** (`select.poll` blocking inside `subprocess.communicate`), and
# under the project's `-n auto` that is ~48 workers each starting their own copy of it
# concurrently.
#
# pytest's `evaluate_condition` (`_pytest/skipping.py`) `eval()`s a *string* condition — and
# `bool()`s a non-string one — during `pytest_runtest_setup`. So the string form moves the probe
# to the moment the skip decision is actually needed, which is still BEFORE any fixture is set up
# (no throwaway container is created for a test that is about to be skipped) and still produces
# the same SKIPPED outcome with the same reason. The names resolve because pytest merges
# `item.obj.__globals__` — this module's globals — into the eval namespace.
#
# `functools.cache` on the probes keeps this at most one docker invocation per process, matching
# the old import-time "asked once" behaviour rather than re-probing per test.
#
# Do not "simplify" these back to bare calls: that reintroduces the cost, silently.


# ---------------------------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------------------------


@pytest.fixture
def pg_container(isolated_pg: str) -> str:
    """The session's shared throwaway, network-isolated Postgres (``tests/integration/conftest.py``).

    Was a private ``docker run`` per test. Measured on the 2026-09-07 gate's own
    ``integration.xml``, this module's four Tier 2 tests cost 86.9-146.5 s each and did
    essentially no work: the whole of it was ``docker run`` + ``initdb`` on this host's md
    RAID + ``docker rm -f``. ``isolated_pg`` pays that once for the session and drops every
    database the test created afterwards (``WITH (FORCE)``), so the isolation guarantee is
    unchanged — see that conftest for the full argument and the measurement table.

    **Why this suite may share it**: every Tier 2 operation is DATABASE-scoped
    (``CREATE``/``DROP DATABASE``, ``pg_dump -Fc``, ``pg_restore``, mutating
    ``alembic_version``), and each test names its own database (``otrestore600_docbug``,
    ``_fixed``, ``_rollback``, ``_verify_mismatch``) — distinct from the ``otrestore_*``
    names the sibling suite uses in the same cluster. Nothing here restarts the server or
    touches cluster-level state (roles, ``ALTER SYSTEM``, ``pg_hba``); that was checked, not
    assumed. A test which needs any of those must take a private container and say why.

    Tier 1 is the exception and keeps ``networked_pg`` below: it needs a real bridge network,
    which is incompatible with the shared container's ``--network none`` posture.
    """
    return isolated_pg


@pytest.fixture
def networked_pg(tmp_path: Path) -> Iterator[tuple[str, str, str]]:
    """(network, pg_container, password) for Tier 1: a Postgres reachable from a SECOND
    throwaway container over a private bridge network with no published ports — never from
    the host, and never able to resolve a live compose service name.

    Deliberately NOT the shared ``isolated_pg`` container: Tier 1's whole point is that the
    real ``run_pg_dump`` runs inside a *separate* backend-image container and connects over
    TCP, and the shared container is ``--network none`` precisely so it can never route
    anywhere. Weakening that for every exec-only suite in order to save one container start
    here is the wrong trade — so this one keeps its own, with ``--tmpfs`` for the same ~20x
    ``initdb`` win the shared container gets.
    """
    net_name = f"ot-restore600-net-{uuid.uuid4().hex[:12]}"
    pg_name = f"ot-restore600-netpg-{uuid.uuid4().hex[:12]}"
    image = _postgres_image_tag()
    password = uuid.uuid4().hex

    # Both creations sit INSIDE the try whose finally removes them: `docker network create`
    # / `docker run` can fail after the daemon has already created the object.
    try:
        created_net = _run(
            ["docker", "network", "create", "--label", TEST_ARTIFACT_LABEL, net_name]
        )
        assert created_net.returncode == 0, f"failed to create test network: {created_net.stderr}"
        try:
            started = _run(
                [
                    "docker",
                    "run",
                    "-d",
                    "--network",
                    net_name,
                    "--name",
                    pg_name,
                    "--label",
                    throwaway_pg.CONTAINER_LABEL,
                    "--label",
                    TEST_ARTIFACT_LABEL,
                    # PGDATA on a tmpfs: measured 62-92 s -> 4.6 s to accept connections on
                    # this host (throwaway_pg.py's table). Safe because nothing restarts this
                    # container and the data is meant to die with it.
                    "--tmpfs",
                    "/var/lib/postgresql/data",
                    "-e",
                    f"POSTGRES_PASSWORD={password}",
                    image,
                ]
            )
            assert started.returncode == 0, f"failed to start postgres: {started.stderr}"
            _wait_ready(pg_name)
            yield net_name, pg_name, password
        finally:
            _run(["docker", "rm", "-f", pg_name])
    finally:
        _run(["docker", "network", "rm", net_name])


def _pg_dump_custom_bytes(container: str, dbname: str) -> bytes:
    """Tier 2's cheap artifact producer — SAME format flags as run_pg_dump, run locally
    inside the container via peer trust instead of a --dbname URL (see module docstring).
    """
    result = subprocess.run(  # fixed argv, no shell
        [
            "docker",
            "exec",
            container,
            "pg_dump",
            "--format=custom",
            "--no-owner",
            "--no-acl",
            "-U",
            _DB_USER,
            dbname,
        ],
        capture_output=True,
    )
    assert result.returncode == 0, f"pg_dump --format=custom failed: {result.stderr!r}"
    return result.stdout


def test_the_backup_service_module_exists() -> None:
    """The container command imports it by name, so a move shows up here and not as an ImportError
    from a docker run that the missing-image skip would otherwise hide."""
    assert importlib.util.find_spec(_BACKUP_SERVICE) is not None
    assert (_REPO_ROOT / "backend" / Path(*_BACKUP_SERVICE.split(".")).with_suffix(".py")).is_file()


def _run_pg_dump_in_backend_container(
    network: str,
    pg_name: str,
    password: str,
    dbname: str,
    out_dir: Path,
    dump_filename: str,
    *,
    encrypt: bool = False,
    passphrase_file: str = "",
) -> None:
    """Run the REAL backup_service.run_pg_dump inside a throwaway backend-image container."""
    database_url = f"postgresql://{_DB_USER}:{password}@{pg_name}:5432/{dbname}"
    code = (
        "from pathlib import Path; "
        f"import {_BACKUP_SERVICE} as b; "
        f"b.run_pg_dump(Path('/out/{dump_filename}'), encrypt={encrypt!r}, "
        f"passphrase_file={passphrase_file!r}, database_url={database_url!r})"
    )
    result = _run(
        [
            "docker",
            "run",
            "--rm",
            "--name",
            f"ot-restore600-pgdump-{uuid.uuid4().hex[:12]}",
            "--label",
            TEST_ARTIFACT_LABEL,
            *no_compose_identity(_BACKEND_IMAGE),
            "--network",
            network,
            "-v",
            f"{_REPO_ROOT}/backend:/app",
            "-v",
            f"{out_dir}:/out",
            _BACKEND_IMAGE,
            "python",
            "-c",
            code,
        ]
    )
    assert result.returncode == 0, (
        f"run_pg_dump inside {_BACKEND_IMAGE} failed: {result.stderr}\n{result.stdout}"
    )


# ---------------------------------------------------------------------------------------------
# Tier 1 — the trustworthy-evidence test.
# ---------------------------------------------------------------------------------------------


@pytest.mark.skipif("not _backend_image_available()", reason=_BACKEND_IMAGE_SKIP_REASON)
def test_the_real_run_pg_dump_artifact_restores_exactly(
    networked_pg: tuple[str, str, str], tmp_path: Path
) -> None:
    network, pg_name, password = networked_pg
    dbname = "otrestore600_real"
    _seed(pg_name, dbname)

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    dump_filename = "real.dump"
    _run_pg_dump_in_backend_container(network, pg_name, password, dbname, out_dir, dump_filename)

    dump_path = out_dir / dump_filename
    assert dump_path.is_file(), "run_pg_dump did not produce an artifact"
    with dump_path.open("rb") as fh:
        magic = fh.read(5)
    assert magic == b"PGDMP", (
        f"the artifact from the REAL run_pg_dump does not start with PGDMP: {magic!r} — "
        "the format claim (backup_service.PG_DUMP_FORMAT == 'custom') is not what actually ran"
    )

    _drift(pg_name, dbname)
    assert set(_media_filenames(pg_name, dbname)) == {"a.wav", "c.wav", "post_backup.wav"}

    exec_prefix = f"docker exec -i {pg_name}"

    drop_result = _call_common_fn("pg_drop_and_recreate_database", exec_prefix, _DB_USER, dbname)
    assert drop_result.returncode == 0, (
        f"pg_drop_and_recreate_database failed: {drop_result.stderr}"
    )

    replay_result = _call_common_fn(
        "pg_replay_custom_dump", exec_prefix, _DB_USER, dbname, str(dump_path)
    )
    assert replay_result.returncode == 0, f"pg_replay_custom_dump failed: {replay_result.stderr}"

    verify_result = _call_common_fn(
        "pg_verify_custom_restore", exec_prefix, _DB_USER, dbname, str(dump_path)
    )
    assert verify_result.returncode == 0, (
        f"pg_verify_custom_restore reported a mismatch: {verify_result.stdout}"
    )

    assert set(_media_filenames(pg_name, dbname)) == {"a.wav", "b.wav", "c.wav"}
    version_rows = _query(pg_name, dbname, "SELECT version_num FROM alembic_version;").splitlines()
    assert version_rows == ["v0392_seed"]
    speaker_persona_exists = _query(
        pg_name,
        dbname,
        "SELECT count(*) FROM information_schema.tables "
        "WHERE table_schema = 'public' AND table_name = 'speaker_persona';",
    )
    assert speaker_persona_exists == "0"


# ---------------------------------------------------------------------------------------------
# Tier 2 — the cheap tests (same argv, no per-test container spawn).
# ---------------------------------------------------------------------------------------------


def test_documented_pg_restore_into_a_populated_database_corrupts_alembic_version(
    pg_container: str, tmp_path: Path
) -> None:
    """Pin the bug as a property of pg_restore itself (the "fix the doc's missing redirect"
    shape), the way #599 pinned psql's silent-success bug. Assert on STATE, never exit code:
    pg_restore returns 1 here (unlike psql's 0), but has ALREADY committed the partial damage
    by the time it does — the nonzero exit is not the safety property it looks like (measured).
    """
    container = pg_container
    dbname = "otrestore600_docbug"
    _seed(container, dbname)

    dump_bytes = _pg_dump_custom_bytes(container, dbname)
    dump_path = tmp_path / "backup.dump"
    dump_path.write_bytes(dump_bytes)

    _drift(container, dbname)

    # The literally-documented (pre-fix) command, redirect added — backup-restore.md's shape
    # once the "could not open input file" bug is naively patched.
    with dump_path.open("rb") as dump_fh:
        result = subprocess.run(  # fixed argv, no shell
            ["docker", "exec", "-i", container, "pg_restore", "-U", _DB_USER, "-d", dbname],
            stdin=dump_fh,
            capture_output=True,
        )

    assert result.returncode != 0, (
        "this test pins pg_restore exiting nonzero on a populated target — if pg_restore's "
        "own behavior changed to exit 0, the test's premise needs re-checking, not the app"
    )

    filenames = set(_media_filenames(container, dbname))
    assert filenames == {"a.wav", "c.wav", "post_backup.wav"}, (
        f"expected the drifted (unrestored) data to SURVIVE the failed bare pg_restore, got {filenames}"
    )

    speaker_persona_exists = _query(
        container,
        dbname,
        "SELECT count(*) FROM information_schema.tables "
        "WHERE table_schema = 'public' AND table_name = 'speaker_persona';",
    )
    assert speaker_persona_exists == "1", (
        "the later-migration table (created during drift) must survive too — a bare pg_restore "
        "has no --clean and only touches objects it knows about"
    )

    version_rows = _query(
        container, dbname, "SELECT version_num FROM alembic_version ORDER BY version_num;"
    )
    row_count = len([line for line in version_rows.splitlines() if line])
    assert row_count == 2, (
        "this is #600's silent-corruption half: the backup's alembic_version row does not "
        f"collide on primary key with the drifted row, so BOTH survive despite the nonzero "
        f"exit. Got {row_count} row(s): {version_rows!r}"
    )


def test_custom_format_restore_flow_replaces_the_database_exactly(
    pg_container: str, tmp_path: Path
) -> None:
    container = pg_container
    dbname = "otrestore600_fixed"
    _seed(container, dbname)

    dump_bytes = _pg_dump_custom_bytes(container, dbname)
    dump_path = tmp_path / "backup.dump"
    dump_path.write_bytes(dump_bytes)

    _drift(container, dbname)
    assert set(_media_filenames(container, dbname)) == {"a.wav", "c.wav", "post_backup.wav"}

    exec_prefix = f"docker exec -i {container}"

    drop_result = _call_common_fn("pg_drop_and_recreate_database", exec_prefix, _DB_USER, dbname)
    assert drop_result.returncode == 0, (
        f"pg_drop_and_recreate_database failed: {drop_result.stderr}"
    )

    replay_result = _call_common_fn(
        "pg_replay_custom_dump", exec_prefix, _DB_USER, dbname, str(dump_path)
    )
    assert replay_result.returncode == 0, f"pg_replay_custom_dump failed: {replay_result.stderr}"

    verify_result = _call_common_fn(
        "pg_verify_custom_restore", exec_prefix, _DB_USER, dbname, str(dump_path)
    )
    assert verify_result.returncode == 0, (
        f"pg_verify_custom_restore reported a mismatch: {verify_result.stdout}"
    )

    assert set(_media_filenames(container, dbname)) == {"a.wav", "b.wav", "c.wav"}

    speaker_persona_exists = _query(
        container,
        dbname,
        "SELECT count(*) FROM information_schema.tables "
        "WHERE table_schema = 'public' AND table_name = 'speaker_persona';",
    )
    assert speaker_persona_exists == "0", (
        "speaker_persona (the later-migration table) must not survive an exact restore"
    )

    version_rows = _query(
        container, dbname, "SELECT version_num FROM alembic_version;"
    ).splitlines()
    assert version_rows == ["v0392_seed"]

    extension_present = _query(
        container, dbname, "SELECT extname FROM pg_extension WHERE extname = 'uuid-ossp';"
    )
    assert extension_present == "uuid-ossp"


def test_a_failed_custom_replay_rolls_back_whole(pg_container: str, tmp_path: Path) -> None:
    """A plausible real corruption: an interrupted S3 download leaves a truncated archive.
    Assert pg_replay_custom_dump fails AND the public table count is zero — --single-transaction
    must not leave a hybrid schema, matching #599's plain-SQL rollback guarantee.
    """
    container = pg_container
    dbname = "otrestore600_rollback"
    _seed(container, dbname)

    dump_bytes = _pg_dump_custom_bytes(container, dbname)
    dump_path = tmp_path / "backup.dump"
    dump_path.write_bytes(dump_bytes)

    truncated_path = tmp_path / "truncated.dump"
    # Cut the archive in half — a plausible interrupted-transfer shape. Long enough to pass
    # pg_restore's own header sniff and start actually replaying before it hits EOF.
    truncated_path.write_bytes(dump_bytes[: len(dump_bytes) // 2])

    exec_prefix = f"docker exec -i {container}"

    drop_result = _call_common_fn("pg_drop_and_recreate_database", exec_prefix, _DB_USER, dbname)
    assert drop_result.returncode == 0, (
        f"pg_drop_and_recreate_database failed: {drop_result.stderr}"
    )

    replay_result = _call_common_fn(
        "pg_replay_custom_dump", exec_prefix, _DB_USER, dbname, str(truncated_path)
    )
    assert replay_result.returncode != 0, (
        "replaying a truncated archive must fail, not silently succeed"
    )

    table_count = _query(
        container,
        dbname,
        "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public';",
    )
    assert table_count == "0", (
        "a failed pg_restore replay must roll back the WHOLE transaction "
        f"(--single-transaction), leaving zero tables — got {table_count}"
    )


def test_pg_verify_custom_restore_fails_on_a_mismatched_database(
    pg_container: str, tmp_path: Path
) -> None:
    """The must-fire case for the verifier itself (issue #431's lesson): without this, a
    verifier that matches nothing reports a clean restore forever.
    """
    container = pg_container
    dbname = "otrestore600_verify_mismatch"
    _seed(container, dbname)

    dump_bytes = _pg_dump_custom_bytes(container, dbname)
    dump_path = tmp_path / "backup.dump"
    dump_path.write_bytes(dump_bytes)

    exec_prefix = f"docker exec -i {container}"

    drop_result = _call_common_fn("pg_drop_and_recreate_database", exec_prefix, _DB_USER, dbname)
    assert drop_result.returncode == 0, (
        f"pg_drop_and_recreate_database failed: {drop_result.stderr}"
    )

    replay_result = _call_common_fn(
        "pg_replay_custom_dump", exec_prefix, _DB_USER, dbname, str(dump_path)
    )
    assert replay_result.returncode == 0, f"pg_replay_custom_dump failed: {replay_result.stderr}"

    # Mutate the freshly-restored database so it no longer matches the backup it came from.
    _exec_sql(container, dbname, "DELETE FROM alembic_version;")

    verify_result = _call_common_fn(
        "pg_verify_custom_restore", exec_prefix, _DB_USER, dbname, str(dump_path)
    )
    assert verify_result.returncode != 0, (
        "pg_verify_custom_restore must FAIL when the live database no longer matches the "
        "backup's alembic head — a verifier that always passes is exactly the #431 failure mode"
    )


@pytest.mark.skipif("not _backend_image_available()", reason=_BACKEND_IMAGE_SKIP_REASON)
@pytest.mark.skipif("not _backend_image_has_gpg()", reason=_GPG_SKIP_REASON)
def test_gpg_encrypted_scheduled_artifact_round_trips(
    networked_pg: tuple[str, str, str], tmp_path: Path
) -> None:
    """The encrypted variant of the REAL feature (backup.encrypt), which nothing tested
    before this. Also asserts the plaintext .dump was unlinked (run_pg_dump:723) — a claim
    previously made only by a mocked unit test.
    """
    network, pg_name, password = networked_pg
    dbname = "otrestore600_gpg"
    _seed(pg_name, dbname)

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    # Must live UNDER out_dir — that's the only directory bind-mounted (as /out) into the
    # throwaway backend container, so a passphrase file written outside it would be invisible
    # to run_pg_dump no matter how correct the in-container path string looks.
    passphrase_file_host = out_dir / "passphrase.txt"
    passphrase_file_host.write_text("correct horse battery staple\n", encoding="utf-8")

    dump_filename = "encrypted.dump"
    _run_pg_dump_in_backend_container(
        network,
        pg_name,
        password,
        dbname,
        out_dir,
        dump_filename,
        encrypt=True,
        passphrase_file="/out/passphrase.txt",
    )

    plaintext_path = out_dir / dump_filename
    gpg_path = out_dir / f"{dump_filename}.gpg"
    assert not plaintext_path.exists(), (
        "run_pg_dump must unlink the plaintext .dump after encrypting — leaving it defeats "
        "the whole point of --encrypt"
    )
    assert gpg_path.is_file(), "expected a .dump.gpg envelope"

    # Decrypt on the host exactly as opentr.sh does (gpg IS present on the host — only
    # pg_dump/pg_restore are missing, per the module docstring).
    if shutil.which("gpg") is None:
        pytest.skip("gpg not available on this host — cannot exercise the decrypt-on-host half")

    decrypted_path = tmp_path / "decrypted.dump"
    decrypt_result = subprocess.run(  # fixed argv, no shell
        [
            "gpg",
            "--batch",
            "--yes",
            "--passphrase-file",
            str(passphrase_file_host),
            "--output",
            str(decrypted_path),
            "--decrypt",
            str(gpg_path),
        ],
        capture_output=True,
    )
    assert decrypt_result.returncode == 0, f"gpg decrypt failed: {decrypt_result.stderr!r}"
    with decrypted_path.open("rb") as fh:
        assert fh.read(5) == b"PGDMP"

    _drift(pg_name, dbname)

    exec_prefix = f"docker exec -i {pg_name}"
    drop_result = _call_common_fn("pg_drop_and_recreate_database", exec_prefix, _DB_USER, dbname)
    assert drop_result.returncode == 0, (
        f"pg_drop_and_recreate_database failed: {drop_result.stderr}"
    )

    replay_result = _call_common_fn(
        "pg_replay_custom_dump", exec_prefix, _DB_USER, dbname, str(decrypted_path)
    )
    assert replay_result.returncode == 0, f"pg_replay_custom_dump failed: {replay_result.stderr}"

    verify_result = _call_common_fn(
        "pg_verify_custom_restore", exec_prefix, _DB_USER, dbname, str(decrypted_path)
    )
    assert verify_result.returncode == 0, (
        f"pg_verify_custom_restore reported a mismatch: {verify_result.stdout}"
    )
    assert set(_media_filenames(pg_name, dbname)) == {"a.wav", "b.wav", "c.wav"}
