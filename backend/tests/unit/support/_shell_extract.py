"""Helpers for the shell-script tests: run bash snippets and lift functions/case arms out of the user-facing scripts."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

from tests.unit.tooling._opentr_source import opentr_module_for

REPO_ROOT = Path(__file__).resolve().parents[4]

# opentr.sh links the main checkout's .env into a worktree it runs in; the shell tests run it
# from the checkout root, so they would litter the worktree. This opts the whole process out.
os.environ.setdefault("OPENTR_NO_ENV_LINK", "1")


INSTALLER = REPO_ROOT / "setup-opentranscribe.sh"


MANAGER = REPO_ROOT / "opentranscribe.sh"


DOWNLOADER = REPO_ROOT / "scripts" / "ops" / "download-models.sh"


DOWNLOADER_PY = REPO_ROOT / "scripts" / "ops" / "download-models.py"


COMMON = REPO_ROOT / "scripts" / "lib" / "common.sh"


#: The sourced parts test-upgrade.sh was split into (scripts/release-tests/lib/upgrade-*.sh).
_SPLIT_PART = re.compile(
    r'^source "\$LIB_DIR/(upgrade-(?:multi-hop|phases-[a-z-]+)\.sh)"$', re.MULTILINE
)


def script_text(script: Path) -> str:
    """A script's text with the parts it was split into inlined where it sources them.

    Tests that assert on a scenario's text (what it calls, in which order) read it through this,
    so a split by concern does not change what they see.
    """
    text = script.read_text(encoding="utf-8")
    return _SPLIT_PART.sub(
        lambda m: (script.parent / "lib" / m.group(1)).read_text(encoding="utf-8").rstrip("\n"),
        text,
    )


#: The concerns scripts/lib/common.sh sources from beside itself, in the order it loads them.
COMMON_MODULES = ("pg-restore.sh", "stack-health.sh", "voiceprint-backup.sh", "backup.sh")


def common_text() -> str:
    """scripts/lib/common.sh with the modules it sources inlined, as a shell that sourced it sees it."""
    return "\n".join(
        path.read_text(encoding="utf-8")
        for path in [COMMON, *(COMMON.parent / m for m in COMMON_MODULES)]
    )


def stage_common(lib_dir: Path) -> None:
    """Copy scripts/lib/common.sh and the modules it sources into ``lib_dir``, as a release ships them."""
    lib_dir.mkdir(parents=True, exist_ok=True)
    for path in [COMMON, *(COMMON.parent / m for m in COMMON_MODULES)]:
        (lib_dir / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")


def _split_parts(script: Path) -> list[Path]:
    """The script itself, then the parts it sources that hold its functions."""
    if script == COMMON:
        return [COMMON, *(COMMON.parent / m for m in COMMON_MODULES)]
    text = script.read_text(encoding="utf-8")
    return [script, *(script.parent / "lib" / n for n in _SPLIT_PART.findall(text))]


def extract_function(script: Path, name: str) -> str:
    """Pull one shell function out of a script so it can be run in isolation.

    Two definition shapes exist. opentranscribe.sh ships standalone to end users, so
    read_env_value/resolve_default_branch are defined inside an
    ``if ! declare -F <name>; then ... fi`` guard (common.sh's copy wins when present) —
    they are indented, and a ``^name()`` match cannot see them. Extracting the whole
    guard block yields valid bash either way.

    ``opentr.sh`` is a dispatcher over ``scripts/cli/opentr-*.sh`` modules (CLI-1), so a function
    asked of it is read from the module that defines it.
    """
    if script == REPO_ROOT / "opentr.sh":
        script = opentr_module_for(name)
    out = ""
    for part in _split_parts(script):
        out = subprocess.run(
            ["sed", "-n", f"/^{name}()/,/^}}/p", str(part)],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        if out.strip():
            break
    if not out.strip():
        out = subprocess.run(
            ["sed", "-n", rf"/^if ! declare -F {name}\b/,/^fi$/p", str(script)],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    assert out.strip(), f"{name}() not found in {script.name}"
    return out


def extract_functions(script: Path, names: list[str]) -> str:
    """Pull several shell functions out of a script, in the order given.

    A command that was decomposed into named steps (``cmd_update`` and its ``update_*``
    helpers) needs the whole set to run in isolation; naming them here keeps each test
    explicit about which pieces of the script it exercises, and lets it stub the rest.
    """
    return "\n".join(extract_function(script, name) for name in names)


def extract_release_verify_block(script: Path = INSTALLER) -> str:
    """The release-signature verifier the installer embeds between its release-verify markers.

    Download-loop tests that extract the installer's functions must also define these (the loop calls
    them) and run with ``OPENTRANSCRIBE_ALLOW_UNSIGNED=true``: they exercise the download logic, not
    the signature check, which test_release_signing_verify.py covers.
    """
    out = subprocess.run(
        [
            "sed",
            "-n",
            r"/^# --- BEGIN release-verify/,/^# --- END release-verify ---$/p",
            str(script),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert out.strip(), f"release-verify block not found in {script.name}"
    return out


def run_shell(snippet: str, env: dict[str, str] | None = None, cwd: Path | None = None) -> str:
    proc = subprocess.run(
        ["bash", "-c", snippet],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", **(env or {})},
        cwd=str(cwd) if cwd else None,
    )
    return (proc.stdout + proc.stderr).strip()


requires_install_scripts = pytest.mark.skipif(
    not INSTALLER.exists(), reason="install scripts not present in this checkout"
)
