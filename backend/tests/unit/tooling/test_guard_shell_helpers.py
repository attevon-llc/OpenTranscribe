"""Tests for the shell-helper ratchet in ``scripts/guards/check_shell_helpers.py``."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_SCRIPT = _REPO / "scripts" / "guards" / "check_shell_helpers.py"
REASON = "defined per script when the guard landed; SH-1 moves each onto scripts/lib/log.sh"
INSTALLER = "single-file-installer: downloaded and run alone, so it cannot source scripts/lib"


def _load():
    spec = importlib.util.spec_from_file_location("_guard_shell_helpers_under_test", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


guard = _load()


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    return tmp_path


def _run(root: Path, baseline: str = "", allowlist: str = "", *extra: str) -> int:
    base = root / "baseline.txt"
    allow = root / "allowlist.txt"
    base.write_text(baseline, encoding="utf-8")
    allow.write_text(allowlist, encoding="utf-8")
    argv = ["--root", str(root), "--baseline", str(base), "--allowlist", str(allow), *extra]
    return int(guard.main(argv))


@pytest.mark.parametrize(
    "line",
    [
        "die() { exit 1; }",
        "  log() {",
        "function info {",
        "print_error(){ echo x; }",
        "ok ()   { :; }",
        "print_header() {",
        "err() { echo x >&2; }",
        "warn() {",
        "function step {",
        "pass(){ :; }",
        'command_exists() { command -v "$1"; }',
    ],
)
def test_helper_definitions_are_counted(line: str) -> None:
    assert guard.count_definitions(line + "\n") == 1


@pytest.mark.parametrize(
    "line",
    [
        "# die() {",
        "print_usage() {",
        "print_summary() {",
        "logger() {",
        "die_now() {",
        '  die "message"',
        "info=1",
        "okay() {",
        "error() {",
        "stepper() {",
        "passthrough() {",
        "command_exists_all() {",
    ],
)
def test_other_lines_are_not_helper_definitions(line: str) -> None:
    assert guard.count_definitions(line + "\n") == 0


def test_a_private_helper_fails_and_a_baselined_one_passes(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"scripts/a.sh": "die() { exit 1; }\n"})
    assert _run(root) == 1
    assert _run(root, f"scripts/a.sh\t1\t{REASON}\n") == 0


def test_a_second_helper_in_a_baselined_file_fails(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"scripts/a.sh": "die() { :; }\nlog() { :; }\n"})
    assert _run(root, f"scripts/a.sh\t1\t{REASON}\n") == 1


def test_scripts_lib_may_define_helpers(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"scripts/lib/log.sh": "die() { exit 1; }\n", "scripts/b.sh": ":\n"})
    assert _run(root) == 0


def test_the_single_file_installer_is_allowlisted(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"setup-x.sh": "print_info() { :; }\nprint_error() { :; }\n"})
    assert _run(root) == 1
    assert _run(root, "", f"setup-x.sh\t2\t{INSTALLER}\n") == 0


def test_an_allowlist_reason_outside_the_classes_is_refused(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"setup-x.sh": "die() { :; }\n"})
    assert _run(root, "", "setup-x.sh\t1\tbecause we said so, honest\n") == 2


def test_tighten_drops_a_stale_entry_and_empty_ignores_the_baseline(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"scripts/a.sh": "die() { :; }\n"})
    base = f"scripts/a.sh\t1\t{REASON}\n"
    assert _run(root, base) == 0
    assert _run(root, base, "", "--empty") == 1
    second = tmp_path / "second"
    second.mkdir()
    root2 = _repo(second, {"scripts/a.sh": ":\n"})
    assert _run(root2, base, "", "--tighten") == 0
    assert (root2 / "baseline.txt").read_text(encoding="utf-8") == ""


def test_a_root_that_is_not_a_repository_fails_closed(tmp_path: Path) -> None:
    assert _run(tmp_path) == 2
