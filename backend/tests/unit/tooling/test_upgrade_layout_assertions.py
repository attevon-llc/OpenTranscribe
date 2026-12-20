"""The Scenario B variants judge the install layout from the target's own manifest.

``scripts/release-tests/lib/upgrade-layout.sh`` must hold before the overlays move (a release that
still lists root overlays) and after (a release that lists them elsewhere), without naming a path.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

_REPO = Path(__file__).resolve().parents[4]
_LIB = _REPO / "scripts" / "release-tests" / "lib" / "upgrade-layout.sh"

ROOT_MANIFEST = (
    "docker-compose.yml\n"
    "docker-compose.prod.yml\tpreserve\n"  # move-map: keep
    "docker-compose.nginx.yml\n"  # move-map: keep
)
MOVED_MANIFEST = "# comment\ndocker-compose.yml\nelsewhere/compose/prod.yml\nelsewhere/compose/gpu.yml\toptional\n"
OLD_FILES = (
    "docker-compose.yml",
    "docker-compose.prod.yml",  # move-map: keep
    "docker-compose.nginx.yml",  # move-map: keep
    "docker-compose.offline.yml",  # move-map: keep
)


def _install(root: Path, name: str, files: tuple[str, ...]) -> Path:
    d = root / name
    d.mkdir()
    for f in files:
        p = d / f
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x\n", encoding="utf-8")
    return d


def _run(fn: str, *args: str) -> list[str]:
    done = subprocess.run(
        ["bash", "-c", f'source "{_LIB}"; {fn} "$@"', "_", *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return [line for line in done.stdout.splitlines() if line]


def _all_findings(source: Path, upgraded: Path, manifest: Path, chain: str) -> dict[str, list[str]]:
    return {
        "chain": _run("uv_layout_chain_unlisted", chain, str(manifest)),
        "root": _run("uv_layout_root_unlisted", str(upgraded), str(manifest)),
        "unbacked": _run("uv_layout_unbacked", str(source), str(upgraded), str(manifest)),
    }


def test_root_layout_target_passes_without_a_backup_when_nothing_was_dropped(
    tmp_path: Path,
) -> None:
    manifest = tmp_path / "m.txt"
    manifest.write_text(ROOT_MANIFEST, encoding="utf-8")
    source = _install(tmp_path, "src", OLD_FILES[:3])
    upgraded = _install(tmp_path, "up", OLD_FILES[:3])
    chain = "-f docker-compose.yml -f docker-compose.prod.yml -f ./docker-compose.nginx.yml"  # move-map: keep
    assert _all_findings(source, upgraded, manifest, chain) == {
        "chain": [],
        "root": [],
        "unbacked": [],
    }


def test_root_layout_target_requires_a_backup_for_a_dropped_overlay(tmp_path: Path) -> None:
    manifest = tmp_path / "m.txt"
    manifest.write_text(ROOT_MANIFEST, encoding="utf-8")
    source = _install(tmp_path, "src", OLD_FILES)
    upgraded = _install(tmp_path, "up", OLD_FILES[:3])
    assert _run("uv_layout_unbacked", str(source), str(upgraded), str(manifest)) == [
        "docker-compose.offline.yml"  # move-map: keep
    ]
    backup = upgraded / "backups" / "layout-20260101T000000Z"
    backup.mkdir(parents=True)
    (backup / "docker-compose.offline.yml").write_text("x\n", encoding="utf-8")  # move-map: keep
    assert _run("uv_layout_unbacked", str(source), str(upgraded), str(manifest)) == []


def test_moved_layout_target_needs_root_overlays_gone_and_backed_up(tmp_path: Path) -> None:
    manifest = tmp_path / "m.txt"
    manifest.write_text(MOVED_MANIFEST, encoding="utf-8")
    source = _install(tmp_path, "src", OLD_FILES)
    left_behind = _install(tmp_path, "bad", OLD_FILES)
    bad = _all_findings(
        source,
        left_behind,
        manifest,
        "-f docker-compose.yml -f docker-compose.prod.yml",  # move-map: keep
    )
    assert bad["chain"] == ["docker-compose.prod.yml"]  # move-map: keep
    assert bad["root"] == [
        "docker-compose.nginx.yml",  # move-map: keep
        "docker-compose.offline.yml",  # move-map: keep
        "docker-compose.prod.yml",  # move-map: keep
    ]
    assert len(bad["unbacked"]) == 3

    migrated = _install(
        tmp_path,
        "good",
        ("docker-compose.yml", "elsewhere/compose/prod.yml", "elsewhere/compose/gpu.yml"),
    )
    backup = migrated / "backups" / "layout-20260101T000000Z"
    for f in OLD_FILES[1:]:
        (backup / f).parent.mkdir(parents=True, exist_ok=True)
        (backup / f).write_text("x\n", encoding="utf-8")
    chain = "-f docker-compose.yml -f elsewhere/compose/prod.yml -f elsewhere/compose/gpu.yml"
    assert _all_findings(source, migrated, manifest, chain) == {
        "chain": [],
        "root": [],
        "unbacked": [],
    }


def test_an_empty_chain_is_a_finding() -> None:
    assert _run("uv_layout_chain_unlisted", "", "/nonexistent") == [
        "(compose-files printed no chain)"
    ]
