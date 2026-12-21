"""validate-deployments.sh must not depend on operator state, and must still catch a broken chain.

`opentr.sh --dry-run` writes nothing, so the chain it prints names two generated overlays
(`.fresh/<name>.yml`, `scripts/ops/pki/test-certs/pki-test.compose.yml`) that do not exist in a fresh
checkout, and a prod+nginx chain exits unless gitignored TLS files exist. The validator supplies
those itself; any OTHER missing chain file must still fail.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]

pytestmark = pytest.mark.skipif(
    shutil.which("docker") is None, reason="docker compose is required to resolve the chain"
)


def _tracked(*pathspecs: str) -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z", "--", *pathspecs],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [p for p in out.split("\0") if p]


@pytest.fixture(scope="module")
def tree(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A fresh-checkout stand-in: tracked launcher, compose files and scripts only."""
    root = tmp_path_factory.mktemp("validate-deployments-tree")
    wanted = _tracked(
        "opentr.sh",
        "VERSION",
        ".env.example",
        "docker-compose*.yml",
        "deploy/compose",
        "docker",
        "nginx",
        "scripts",
        "docs-site/docs/operations/deployment-configuration.md",
    )
    for rel in wanted:
        src = REPO_ROOT / rel
        if not src.is_file():
            continue
        dst = root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst, follow_symlinks=False)
    return root


def _run(
    root: Path, only: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "scripts/guards/validate-deployments.sh", "--only", only],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


@pytest.mark.parametrize("name", ["dev-fresh", "prod-nginx-pki", "prod-pki"])
def test_generated_overlays_do_not_fail_a_fresh_checkout(tree: Path, name: str) -> None:
    assert not (tree / ".fresh").exists()
    result = _run(tree, name)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "FAIL" not in result.stdout
    assert "PASS" in result.stdout and name in result.stdout


def test_a_bound_port_under_an_inherited_base_does_not_fail_the_fresh_row(tree: Path) -> None:
    """D-067: the gate exports POSTGRES_PORT for its own database; the fresh row adds its offset
    to it. A socket on the sum (here held by the test, on a busy host by anything) is the state of
    the moment, not a broken chain."""
    offset = int(
        subprocess.run(
            ["python3", "scripts/lib/port_blocks.py", "offset", "validate"],
            cwd=tree,
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        ).stdout
    )
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        held.listen()
        port = held.getsockname()[1]
        assert port > offset
        result = _run(tree, "dev-fresh", env={**os.environ, "POSTGRES_PORT": str(port - offset)})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "already bound" not in result.stdout + result.stderr


def test_a_failed_dry_run_is_reported_with_its_reason(tree: Path) -> None:
    """A dry run that exits non-zero is a FAIL that says why, never a chain file named after it."""
    result = _run(tree, "dev-cpu", env={**os.environ, "OT_FOOTPRINT": "no-such-footprint"})
    assert result.returncode != 0, result.stdout
    assert "dev-cpu  opentr.sh --dry-run failed: footprint: " in result.stdout, result.stdout
    assert "missing file" not in result.stdout, result.stdout


def test_an_inherited_nginx_server_name_does_not_fail_a_fresh_checkout(tree: Path) -> None:
    """A gate shell that sourced a real env file exports NGINX_SERVER_NAME into the validator."""
    result = _run(tree, "prod-nginx-pki", env={**os.environ, "NGINX_SERVER_NAME": "host.example"})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "SSL certificates not found" not in result.stdout + result.stderr


def test_a_genuinely_missing_chain_file_still_fails(tree: Path) -> None:
    (tree / "deploy/compose/dev/docker-compose.dev.yml").rename(
        tree / "docker-compose.override.yml.gone"
    )
    try:
        result = _run(tree, "dev-cpu")
    finally:
        (tree / "docker-compose.override.yml.gone").rename(
            tree / "deploy/compose/dev/docker-compose.dev.yml"
        )
    assert result.returncode != 0, result.stdout
    assert (
        "chain references a missing file: deploy/compose/dev/docker-compose.dev.yml"
        in result.stdout
    )
