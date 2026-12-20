"""``opentr.sh`` reads each selectable overlay's file from ``deploy/compose/overlays.tsv`` at run time.

Before CLI-1 the table was checked by a test only and the script named every file itself, so the
two could disagree. Now a row change is a chain change: these tests edit a row in a scratch
checkout and read the chain ``start --dry-run`` prints. A missing table or row stops the start
with the cause instead of silently dropping the overlay.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

from tests.fixtures.compose_tree import copy_compose_files

REPO_ROOT = Path(__file__).resolve().parents[4]
TABLE = Path("deploy/compose/overlays.tsv")


def _checkout(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    root = tmp_path / "checkout"
    root.mkdir()
    copy_compose_files(REPO_ROOT, root)
    shutil.copy(REPO_ROOT / "opentr.sh", root / "opentr.sh")
    for folder in ("lib", "cli"):
        shutil.copytree(
            REPO_ROOT / "scripts" / folder,
            root / "scripts" / folder,
            ignore=shutil.ignore_patterns("__pycache__", "*.py", "*.md"),
        )
    stubs = tmp_path / "bin"
    stubs.mkdir()
    for tool, body in (
        ("docker", 'if [ "$1" = info ]; then echo "Runtimes: runc nvidia"; fi'),
        ("nvidia-smi", 'echo "8.6"'),
    ):
        (stubs / tool).write_text(f"#!/bin/bash\n{body}\nexit 0\n", encoding="utf-8")
        (stubs / tool).chmod(0o755)
    probe = tmp_path / "probe"
    probe.write_text("#!/bin/bash\nexit 1\n", encoding="utf-8")
    probe.chmod(0o755)
    env = {
        "PATH": f"{stubs}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "OPENTR_NO_ENV_LINK": "1",
        "OT_PORT_PROBE": str(probe),
    }
    return root, env


def _start(root: Path, env: dict[str, str], *flags: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "opentr.sh", "start", "dev", "--gpu-device", "1", *flags, "--dry-run"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _chain(proc: subprocess.CompletedProcess[str]) -> list[str]:
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return re.findall(r"^\s+- (\S+\.yml)$", proc.stdout, re.MULTILINE)


def _repoint(root: Path, old: str, new: str) -> None:
    """Copy overlay ``old`` to ``new`` and point the table's row at the copy."""
    shutil.copy(root / old, root / new)
    table = root / TABLE
    text = table.read_text(encoding="utf-8")
    assert f"\t{old}\t" in text, old
    table.write_text(text.replace(f"\t{old}\t", f"\t{new}\t"), encoding="utf-8")


def test_a_with_flag_row_change_changes_the_chain(tmp_path: Path) -> None:
    root, env = _checkout(tmp_path)
    old = "deploy/compose/dev/docker-compose.mock-llm.yml"
    new = "deploy/compose/dev/docker-compose.mock-llm-moved.yml"
    assert old in _chain(_start(root, env, "--with-mock-llm"))

    _repoint(root, old, new)
    chain = _chain(_start(root, env, "--with-mock-llm"))
    assert new in chain
    assert old not in chain


def test_the_engine_gpu_row_change_changes_the_chain(tmp_path: Path) -> None:
    root, env = _checkout(tmp_path)
    old = "deploy/compose/docker-compose.engine-gpu.yml"
    new = "deploy/compose/docker-compose.engine-gpu-moved.yml"
    assert old in _chain(_start(root, env))

    _repoint(root, old, new)
    chain = _chain(_start(root, env))
    assert new in chain
    assert old not in chain


def test_a_flag_with_no_row_stops_the_start(tmp_path: Path) -> None:
    root, env = _checkout(tmp_path)
    table = root / TABLE
    rows = table.read_text(encoding="utf-8").splitlines(keepends=True)
    table.write_text(
        "".join(row for row in rows if not row.startswith("--with-smb-test\t")), encoding="utf-8"
    )

    proc = _start(root, env, "--with-smb-test")
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "has no row for '--with-smb-test'" in proc.stderr


def test_a_missing_table_stops_the_start(tmp_path: Path) -> None:
    root, env = _checkout(tmp_path)
    (root / TABLE).unlink()

    proc = _start(root, env)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "overlays.tsv not found" in proc.stderr


CERTS = "deploy/compose/services/docker-compose.pki-certs.yml"
CERT_PATH = "scripts/ops/pki/test-certs/"


def test_every_pki_chain_carries_the_shared_certificate_overlay(tmp_path: Path) -> None:
    root, env = _checkout(tmp_path)
    assert CERTS in _chain(_start(root, env, "--with-pki")), "dev chain"
    prod = subprocess.run(
        ["bash", "opentr.sh", "start", "prod", "--with-pki", "--dry-run"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert CERTS in _chain(prod), "prod chain"


def test_the_hand_written_pki_chains_carry_the_shared_certificate_overlay() -> None:
    for script in (
        "scripts/cli/opentr-lifecycle.sh",
        "scripts/lib/fresh-prod.sh",
        "scripts/cli/opentr-start.sh",
    ):
        assert "docker-compose.pki-certs.yml" in (REPO_ROOT / script).read_text(encoding="utf-8")


def test_only_the_shared_overlay_names_the_certificate_files() -> None:
    for overlay in (
        "deploy/compose/docker-compose.pki.yml",
        "deploy/compose/dev/docker-compose.pki-dev.yml",
    ):
        text = (REPO_ROOT / overlay).read_text(encoding="utf-8")
        assert "/test-certs/" not in text.replace(CERT_PATH + "setup", ""), overlay
    shared = (REPO_ROOT / CERTS).read_text(encoding="utf-8")
    assert all(name in shared for name in ("server.crt", "server.key", "ca.crt"))
