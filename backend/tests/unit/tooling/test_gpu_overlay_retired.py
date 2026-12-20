"""The empty GPU overlay left the release; an installed tree that still holds it must upgrade cleanly.

Every model runs in the engine, whose own overlay (``docker-compose.engine-gpu.yml``) reserves its
card, so ``deploy/compose/docker-compose.gpu.yml`` carried only an empty override. A file that
installed systems name leaves through the upgrade path, not by vanishing: the layout migration
archives it, no chain loads it, no list ships it, and the rollback stage still carries whatever the
tree it replaces held.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from tests.unit.tooling.test_compose_file_selection import BASE
from tests.unit.tooling.test_compose_file_selection import ENGINE_GPU
from tests.unit.tooling.test_compose_file_selection import PROD
from tests.unit.tooling.test_compose_file_selection import _files
from tests.unit.tooling.test_compose_file_selection import _resolve
from tests.unit.tooling.test_manager_layout_migration import MANIFEST
from tests.unit.tooling.test_manager_layout_migration import _backups
from tests.unit.tooling.test_manager_layout_migration import _old_install
from tests.unit.tooling.test_manager_layout_migration import _run_migration
from tests.unit.tooling.test_rollback_stage_carries_every_overlay import _stage_rollback_body

REPO_ROOT = Path(__file__).resolve().parents[4]
RETIRED = "deploy/compose/docker-compose.gpu.yml"
NAME = re.compile(r"docker-compose\.gpu\.yml")


def test_a_leftover_retired_file_is_never_put_in_the_chain(tmp_path: Path) -> None:
    """An upgraded tree still holds the file until the migration archives it; the manager must ignore it."""
    chain, _ = _resolve(tmp_path, nvidia_runtime=True, overlays=(BASE, PROD, RETIRED, ENGINE_GPU))
    assert _files(chain) == [BASE, PROD, ENGINE_GPU], chain


def test_the_layout_migration_archives_the_retired_file_from_an_installed_tree(
    tmp_path: Path,
) -> None:
    install = _old_install(tmp_path)
    (install / RETIRED).write_text("# empty override\n")
    (install / "release-manifest.txt.previous").write_text(
        MANIFEST.read_text(encoding="utf-8") + f"{RETIRED}\n"
    )

    out = _run_migration(tmp_path, install, previous="release-manifest.txt.previous")

    assert "RC:0" in out, out
    [backup] = _backups(install)
    assert not (install / RETIRED).exists(), "the retired overlay is still in the install"
    assert (backup / RETIRED).read_text() == "# empty override\n"


def test_no_release_list_ships_the_retired_file() -> None:
    assert not (REPO_ROOT / RETIRED).exists(), "the file is still in the tree"
    shipping = [
        "release-manifest.txt",
        "deploy/compose/overlays.tsv",
        "scripts/build/build-offline-package.sh",
        "scripts/build/build-windows-installer.sh",
        "scripts/ops/install-offline-package.sh",
    ]
    named = [f for f in shipping if NAME.search((REPO_ROOT / f).read_text(encoding="utf-8"))]
    assert named == [], named


def test_the_rollback_stage_carries_the_old_releases_copy_by_enumeration(tmp_path: Path) -> None:
    """Rollback copies whatever the replaced tree held; it never names the retired file."""
    patch_lib = REPO_ROOT / "scripts" / "release-tests" / "lib" / "compose-patch.sh"
    for rel in (RETIRED, ENGINE_GPU, "docker-compose.yml"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("services: {}\n")
    done = subprocess.run(
        ["bash", "-c", f'source "{patch_lib}"; cp_compose_files "$1"', "_", str(tmp_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert RETIRED in done.stdout.split(), done.stdout

    assert not NAME.search(_stage_rollback_body()), (
        "the rollback stage still names the retired file"
    )


def _drop_retired(extra: str) -> subprocess.CompletedProcess[str]:
    """Run the manager's ``drop_retired_overlays`` on ``extra`` with its own legacy overlay list."""
    text = (REPO_ROOT / "opentranscribe.sh").read_text(encoding="utf-8")
    legacy = re.search(r"^OT_LAYOUT_LEGACY_OVERLAYS=\(.*?^\)", text, re.M | re.S)
    func = re.search(r"^drop_retired_overlays\(\) \{.*?^\}", text, re.M | re.S)
    assert legacy and func, (
        "the legacy list or drop_retired_overlays is missing from opentranscribe.sh"
    )
    script = f'YELLOW=""; NC=""\n{legacy.group(0)}\n{func.group(0)}\ndrop_retired_overlays "$1"\n'
    return subprocess.run(
        ["bash", "-c", script, "_", extra], capture_output=True, text=True, check=False
    )


def test_a_stored_extra_overlay_for_the_retired_file_is_dropped_with_one_notice() -> None:
    kept = "-f deploy/compose/docker-compose.nginx.yml -f my-site.yml"
    done = _drop_retired(f"-f {RETIRED} {kept}")
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == kept.split(), done.stdout
    assert done.stderr.count("Ignoring") == 1, done.stderr
    # idempotent: a second pass over its own output changes nothing and prints nothing
    again = _drop_retired(done.stdout)
    assert again.stdout == done.stdout
    assert again.stderr == ""


def test_an_extra_list_without_the_retired_file_is_untouched() -> None:
    done = _drop_retired("-f a.yml -f b.yml")
    assert done.stdout.split() == ["-f", "a.yml", "-f", "b.yml"]
    assert done.stderr == ""
