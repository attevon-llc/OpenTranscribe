"""An offline package carries the search embedder's tokenizer, or neither builder nor installer goes on.

The air-gapped rehearsal transcribed its upload and search found nothing: the backend reads the
embedder's ``tokenizer.json`` from the engine's verified set (``engine_tokenizer.py``) and has no
other source offline. ``scripts/lib/search-tokenizer.sh`` checks that set the way the backend does
(recorded in ``engine-provision.json``, present, sha256 equal); the builder and installer stop on
any problem it names. The real functions run on scratch directories.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.unit.support._engine_models import SEARCH_REVISION
from tests.unit.support._engine_models import SEARCH_SET
from tests.unit.support._engine_models import provision_search_tokenizer
from tests.unit.support._shell_extract import REPO_ROOT
from tests.unit.support._shell_extract import extract_function
from tests.unit.tooling.test_offline_package_streaming_models import _build

pytestmark = pytest.mark.unit

LIB = REPO_ROOT / "scripts" / "lib" / "search-tokenizer.sh"
BUILDER = REPO_ROOT / "scripts" / "build" / "build-offline-package.sh"
INSTALLER = REPO_ROOT / "scripts" / "ops" / "install-offline-package.sh"


def _bash(script: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "bash",
            "-c",
            f'set -euo pipefail\nsource "{REPO_ROOT}/scripts/lib/log.sh"\nsource "{LIB}"\n{script}',
        ],
        capture_output=True,
        text=True,
        check=False,
        stdin=subprocess.DEVNULL,
        timeout=60,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
    )


def _problems(engine: Path, tmp_path: Path) -> str:
    proc = _bash(f'ot_search_tokenizer_problems "{engine}"', tmp_path)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def test_a_verified_tokenizer_has_no_problem(tmp_path: Path) -> None:
    engine = tmp_path / "engine"
    provision_search_tokenizer(engine)
    assert _problems(engine, tmp_path) == ""


def test_no_record_is_a_problem(tmp_path: Path) -> None:
    (tmp_path / "engine").mkdir()
    assert "no engine-provision.json" in _problems(tmp_path / "engine", tmp_path)


def test_a_record_without_the_search_set_is_a_problem(tmp_path: Path) -> None:
    engine = tmp_path / "engine"
    engine.mkdir()
    (engine / "engine-provision.json").write_text('{\n  "schema": 1,\n  "sets": {}\n}\n')
    assert f"engine set {SEARCH_SET} (search embeddings) is not verified" in _problems(
        engine, tmp_path
    )


def test_a_missing_file_is_a_problem(tmp_path: Path) -> None:
    engine = tmp_path / "engine"
    provision_search_tokenizer(engine).unlink()
    assert f"{SEARCH_SET}/{SEARCH_REVISION}/tokenizer.json is missing" in _problems(
        engine, tmp_path
    )


def test_a_changed_file_is_a_problem_and_another_sets_hash_is_never_read(tmp_path: Path) -> None:
    engine = tmp_path / "engine"
    provision_search_tokenizer(engine).write_bytes(b"changed\n")
    assert "the engine verified" in _problems(engine, tmp_path)


def test_the_builder_refuses_a_package_without_the_search_tokenizer(tmp_path: Path) -> None:
    proc = _build(tmp_path, env={"FAKE_NO_SEARCH_TOKENIZER": "1"})
    assert proc.returncode != 0, proc.stdout
    assert "cannot serve search embeddings offline" in proc.stderr, proc.stdout + proc.stderr


def test_a_built_package_carries_the_search_tokenizer(tmp_path: Path) -> None:
    proc = _build(tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _problems(tmp_path / "package" / "models" / "engine", tmp_path) == ""


def test_the_builder_ships_the_check_to_the_installer() -> None:
    copy = extract_function(BUILDER, "copy_configuration")
    assert 'cp scripts/lib/search-tokenizer.sh "${PACKAGE_DIR}/scripts/lib/"' in copy


def _install_models(tmp_path: Path, provision: bool) -> subprocess.CompletedProcess[str]:
    package = tmp_path / "pkg"
    engine = package / "models" / "engine"
    if provision:
        provision_search_tokenizer(engine)
    else:
        engine.mkdir(parents=True)
        (engine / "engine-provision.json").write_text('{\n  "schema": 1,\n  "sets": {}\n}\n')
    script = "\n".join(
        [
            f'SCRIPT_DIR="{package}"; INSTALL_DIR="{tmp_path / "install"}"',
            "own_model_cache() { :; }; accept_engine_licences() { :; }",
            extract_function(INSTALLER, "require_search_tokenizer"),
            extract_function(INSTALLER, "install_models"),
            "install_models",
        ]
    )
    return _bash(script, tmp_path)


def test_the_installer_refuses_a_package_without_the_search_tokenizer(tmp_path: Path) -> None:
    proc = _install_models(tmp_path, provision=False)
    assert proc.returncode != 0, proc.stdout
    assert "cannot serve search embeddings offline" in proc.stderr, proc.stdout + proc.stderr


def test_the_installer_installs_a_package_with_it(tmp_path: Path) -> None:
    proc = _install_models(tmp_path, provision=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    installed = tmp_path / "install" / "models" / "engine"
    assert (installed / SEARCH_SET / SEARCH_REVISION / "tokenizer.json").is_file()


def test_the_offline_package_check_names_the_same_sets() -> None:
    from app.services.embeddings.engine_tokenizer import ENGINE_TOKENIZER_SETS

    lib = LIB.read_text(encoding="utf-8")
    line = next(x for x in lib.splitlines() if x.startswith("OT_SEARCH_TOKENIZER_SETS="))
    assert sorted(line.split("=", 1)[1].strip('"').split()) == sorted(
        ENGINE_TOKENIZER_SETS.values()
    )
