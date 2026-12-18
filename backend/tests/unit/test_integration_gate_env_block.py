"""The integration gate's ``integration-env`` block exports what the phase needs, and no model id.

The four hybrid integration modules used to skip without ``OPENSEARCH_TEST_MODEL_ID``, which the
gate resolved from the stack's ML Commons registry. Since v0.8.0 the search embedder is the
engine and there is no ML Commons model on a fresh install, so the block resolved nothing and the
tests skipped silently. The tests now embed through the app's own provider
(``tests/fixtures/search_embedder.py``) and the block exports only the synonyms directory.

The REAL ``# --- BEGIN integration-env ---`` block is extracted and run against a fake ``docker``,
so the control flow and the warnings are the real ones.
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
GATE = REPO_ROOT / "scripts" / "test" / "run-integration-tests.sh"


def _block(name: str) -> str:
    text = GATE.read_text(encoding="utf-8")
    start = text.index(f"# --- BEGIN {name} ---")
    end = text.index(f"# --- END {name} ---", start)
    return text[start : text.index("\n", end) + 1]


def _extract_block() -> str:
    """The integration-env block, preceded by the stack block that finds the backend."""
    return _block("stack-redis-env") + _block("integration-env")


def _write_exec(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _run(
    tmp_path: Path, *, synonyms_mount: str = "", synonyms_exported: str | None = None
) -> tuple[str, str, str]:
    """Run the block; returns (INTEGRATION_ENV joined, combined output, docker calls)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (tmp_path / "inspect.out").write_text(synonyms_mount, encoding="utf-8")
    calls = tmp_path / "docker.calls"
    _write_exec(
        bin_dir / "docker",
        "#!/bin/bash\n"
        f'echo "$*" >> "{calls}"\n'
        'if [ "$1" = "ps" ]; then\n'
        '  case "$*" in\n'
        '    *service=redis*) echo "127.0.0.1:5177->6379/tcp" ;;\n'
        '    *) echo "fake-backend" ;;\n'
        "  esac\n"
        "  exit 0\n"
        "fi\n"
        'if [ "$1" = "exec" ]; then\n'
        '  case "$*" in *printenv*) echo "pw"; exit 0 ;; esac\n'
        "fi\n"
        'if [ "$1" = "inspect" ]; then\n'
        f'  cat "{tmp_path}/inspect.out"; exit 0\n'
        "fi\n"
        "exit 0\n",
    )
    snippet = f"""
set -uo pipefail
YELLOW=''; NC=''
COMPOSE_PROJECT_NAME=otfresh-fake
# a8c5ba714: the gate resolves the stack through st_target/st_container (scripts/lib/stack-target.sh)
# and exports the OBSERVED ports, instead of scraping `docker ps` itself. Stand in for that library.
st_container() {{ echo fake-backend; }}
source "{GATE.parents[1] / "lib" / "gate-synonyms-dir.sh"}"
export REDIS_PORT=5177 OPENSEARCH_PORT=9200
{_extract_block()}
echo "ENV=${{INTEGRATION_ENV[*]:-}}"
"""
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    env.pop("SEARCH_SYNONYMS_HOST_DIR", None)
    if synonyms_exported is not None:
        env["SEARCH_SYNONYMS_HOST_DIR"] = synonyms_exported
    proc = subprocess.run(["bash", "-c", snippet], capture_output=True, text=True, env=env)
    assert proc.returncode == 0, proc.stderr
    env_line = next(line for line in proc.stdout.splitlines() if line.startswith("ENV="))
    docker_calls = calls.read_text(encoding="utf-8") if calls.exists() else ""
    return env_line[len("ENV=") :], proc.stdout + proc.stderr, docker_calls


@pytest.mark.unit
def test_gate_script_declares_the_integration_env_block() -> None:
    assert "# --- BEGIN integration-env ---" in GATE.read_text(encoding="utf-8")


@pytest.mark.unit
def test_the_block_resolves_no_ml_commons_model_id(tmp_path: Path) -> None:
    """Nothing asks the backend for a model, probes the cluster for one, or exports an id."""
    assert "OPENSEARCH_TEST_MODEL_ID" not in _block("integration-env")

    value, out, docker_calls = _run(tmp_path, synonyms_mount="/repo/syn")

    assert "MODEL_ID" not in value and "not provisioned" not in out
    assert "exec fake-backend python" not in docker_calls


@pytest.mark.unit
def test_a_fresh_stacks_synonyms_directory_is_read_off_its_opensearch_container(
    tmp_path: Path,
) -> None:
    """A --fresh stack binds its own synonyms directory; the refresh test must write THAT one."""
    fresh_dir = "/repo/.fresh/v080w2/opensearch-synonyms"
    value, _, _ = _run(tmp_path, synonyms_mount=fresh_dir)

    assert value == f"env SEARCH_SYNONYMS_HOST_DIR={fresh_dir}"


@pytest.mark.unit
def test_an_unreadable_synonyms_mount_is_not_exported_and_warns(tmp_path: Path) -> None:
    value, out, _ = _run(tmp_path)

    assert value == ""
    assert "synonyms directory" in out


@pytest.mark.unit
def test_an_operator_exported_synonyms_directory_is_left_untouched(tmp_path: Path) -> None:
    value, out, _ = _run(tmp_path, synonyms_mount="/other", synonyms_exported="/operator/dir")

    assert value == ""
    assert "synonyms directory" not in out
