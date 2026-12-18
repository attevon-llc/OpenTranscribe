"""Anything an install runs ships (plan 04, UPG-1 step 8; the owner rule behind CTR-3).

Three closures, each read from the scripts' text (nothing is run, no Docker):

1. Every file the installed manager sources or runs, followed through ``source``/``.`` lines and
   script paths from ``opentranscribe.sh``, is a row of ``release-manifest.txt``.
2. Every file the offline installer and the offline manager source or run is copied into the
   package by ``scripts/build/build-offline-package.sh``, and every package path the installer reads is
   one the builder writes.
3. Every image a shipped script runs by name (``docker run <image>``) is one the install already
   has (an image of the base compose file) or carries a digest: an air-gapped install pulls
   nothing. ``busybox:latest`` and ``alpine:3`` are the two exceptions below; CTR-3 pins them and
   empties the table.
"""

from __future__ import annotations

import os
import re
import shlex
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]

MANAGER = "opentranscribe.sh"
OFFLINE_SCRIPTS = ("scripts/ops/install-offline-package.sh", "scripts/ops/opentr-offline.sh")
OFFLINE_BUILDER = "scripts/build/build-offline-package.sh"

# image -> owner. CTR-3 pins each image by digest in phase 4 and deletes its row.
IMAGE_EXEMPTIONS = {
    "busybox:latest": "CTR-3",
    "alpine:3": "CTR-3",
}

_PATH_TOKEN = re.compile(r"(?<![\w/.$-])(?:\./)?((?:scripts|nginx|docker)/[\w./-]+\.(?:sh|py))")
_SHELLCHECK_SOURCE = re.compile(r"^\s*#\s*shellcheck\s+source=(\S+)")
# `$SCRIPT_DIR/x.sh` is a file the script reads; `$INSTALL_DIR/x.sh` is where it writes one.
_DIR_VAR_TOKEN = re.compile(
    r"\$\{?(?:SCRIPT_DIR|REPO_ROOT|ROOT_DIR|BASE_DIR)\}?/([\w./-]+\.(?:sh|py))"
)
_VALUE_FLAGS = {
    "-v",
    "-e",
    "-u",
    "-w",
    "-p",
    "-l",
    "--name",
    "--network",
    "--user",
    "--entrypoint",
    "--label",
    "--mount",
    "--gpus",
    "--restart",
    "--memory",
    "--workdir",
    "--env",
    "--volume",
    "--pull",
    "--cpus",
    "--env-file",
    "--platform",
    "--hostname",
}


def _lines(relative: str) -> list[str]:
    return (ROOT / relative).read_text(encoding="utf-8").splitlines()


def _code_lines(relative: str) -> list[str]:
    return [line for line in _lines(relative) if not _is_hint(line)]


def _logical_lines(relative: str) -> list[str]:
    """Lines with backslash continuations joined, so a multi-line `docker run` is one string."""
    joined: list[str] = []
    carry = ""
    for line in _lines(relative):
        if line.rstrip().endswith("\\"):
            carry += line.rstrip()[:-1] + " "
            continue
        joined.append(carry + line)
        carry = ""
    return joined


def _is_hint(line: str) -> bool:
    stripped = line.lstrip()
    return stripped.startswith(("#", "echo", "print_", "printf", "log_", "gr_log"))


def manifest_paths() -> set[str]:
    paths: set[str] = set()
    for line in _lines("release-manifest.txt"):
        if line.strip() and not line.lstrip().startswith("#"):
            paths.add(line.split("\t")[0].strip())
    return paths


def referenced_files(relative: str) -> set[str]:
    """Repo paths a shell file sources or runs: shellcheck source hints and path tokens in code."""
    base = Path(relative).parent
    found: set[str] = set()
    for line in _lines(relative):
        hint = _SHELLCHECK_SOURCE.match(line)
        candidates: list[str] = [hint.group(1)] if hint else []
        if not _is_hint(line):
            candidates += _PATH_TOKEN.findall(line)
            candidates += _DIR_VAR_TOKEN.findall(line)
        for candidate in candidates:
            for option in (Path(candidate), base / candidate):
                # normpath: a script in scripts/ops names its library as ../lib/common.sh.
                resolved = Path(os.path.normpath(option))
                if (ROOT / resolved).is_file():
                    found.add(resolved.as_posix())
                    break
    return found


def follow(start: str) -> set[str]:
    """The files reached from ``start`` (itself included) through sources and runs."""
    seen: set[str] = set()
    todo = [start]
    while todo:
        current = todo.pop()
        if current in seen:
            continue
        seen.add(current)
        if current.endswith(".sh"):
            todo.extend(referenced_files(current))
    return seen


def test_every_file_the_installed_manager_runs_is_in_the_manifest():
    missing = sorted(follow(MANAGER) - manifest_paths())
    assert not missing, (
        f"sourced or run by the installed manager, absent from release-manifest.txt: {missing}"
    )


def test_the_closure_follows_a_sourced_file_to_what_that_file_sources():
    reached = follow(MANAGER)
    assert "scripts/lib/common.sh" in reached
    assert "scripts/lib/release-verify.sh" in reached


def test_a_manifest_row_removed_in_a_copy_is_found_missing():
    rows = manifest_paths()
    needed = follow(MANAGER)
    victim = "scripts/lib/release-verify.sh"
    assert victim in needed and victim in rows
    assert needed - (rows - {victim}) == {victim}


def _builder_destinations() -> set[str]:
    """Package-relative paths build-offline-package.sh writes with `cp <src> "${PACKAGE_DIR}/<dest>"`."""
    written: set[str] = set()
    pattern = re.compile(r'^\s*cp\s+(?:-\w+\s+)?(\S+)\s+"\$\{PACKAGE_DIR\}/([^"]*)"')
    for line in _lines(OFFLINE_BUILDER):
        m = pattern.match(line)
        if m:
            source, dest = m.groups()
            written.add(dest + Path(source).name if dest.endswith("/") or not dest else dest)
    helper = "\n".join(_code_lines("scripts/lib/offline-common.sh"))
    # A path the builder names only to chmod, list or measure is not one it writes.
    named = [
        line
        for line in _code_lines(OFFLINE_BUILDER) + _code_lines("scripts/lib/offline-common.sh")
        if not line.lstrip().startswith(("chmod", "ls ", "du ", "rm "))
    ]
    for rel in re.findall(r"\$\{PACKAGE_DIR\}/([\w.-]+(?:/[\w.-]+)*)", "\n".join(named)):
        written.add(rel)
    # create_checksums (offline-common.sh) writes checksums.sha256 into the package root.
    if "checksums.sha256" in helper and "create_checksums" in "\n".join(
        _code_lines(OFFLINE_BUILDER)
    ):
        written.add("checksums.sha256")
    return written


def _builder_sources() -> set[str]:
    sources: set[str] = set()
    for line in _lines(OFFLINE_BUILDER):
        m = re.match(r'^\s*cp\s+(?:-\w+\s+)?(\S+)\s+"\$\{PACKAGE_DIR\}', line)
        if m:
            sources.add(m.group(1))
    return sources


def test_the_offline_installer_reads_only_package_paths_the_builder_writes():
    written = _builder_destinations()
    wanted: set[str] = set()
    for line in _lines("scripts/ops/install-offline-package.sh"):
        if _is_hint(line):
            continue
        for rel in re.findall(r'"\$SCRIPT_DIR/([\w.-]+(?:/[\w.-]+)*)"', line):
            wanted.add(rel)
    assert wanted, "the installer reads nothing from its own package: the pattern is wrong"
    missing = sorted(
        rel
        for rel in wanted
        if rel not in written and not any(w.startswith(rel + "/") for w in written)
    )
    assert not missing, (
        f"read by install-offline-package.sh, never written by the builder: {missing}"
    )


def test_every_script_the_offline_scripts_run_is_copied_into_the_package():
    sources = _builder_sources()
    needed: set[str] = set()
    for script in OFFLINE_SCRIPTS:
        needed |= referenced_files(script)
    assert needed, "the offline scripts reference no repo script: the pattern is wrong"
    missing = sorted(needed - sources)
    assert not missing, (
        f"sourced or run by the offline scripts, not copied by the builder: {missing}"
    )


def test_every_script_the_offline_installer_tells_the_user_to_run_is_in_the_package():
    """Hints and echo lines included: `Or use: $INSTALL_DIR/scripts/x.sh` names a file the package must carry."""
    written = _builder_destinations()
    named = {
        rel
        for line in _lines("scripts/ops/install-offline-package.sh")
        for rel in re.findall(r"\$\{?INSTALL_DIR\}?/(scripts/[\w./-]+\.(?:sh|py))", line)
    }
    assert named, (
        "the offline installer names no script under $INSTALL_DIR/scripts: the pattern is wrong"
    )
    # The installer copies the package's scripts/ folder as is, so package paths equal install paths.
    missing = sorted(rel for rel in named if rel not in written)
    assert not missing, (
        f"named to the user by install-offline-package.sh, not in the package: {missing}"
    )


def shipped_shell_files() -> list[str]:
    shipped = set(follow(MANAGER) | {"setup-opentranscribe.sh"} | set(OFFLINE_SCRIPTS))
    return sorted(p for p in shipped if p.endswith(".sh"))


def images_run_by_name(relative: str) -> set[str]:
    images: set[str] = set()
    for line in _logical_lines(relative):
        if _is_hint(line):
            continue
        for tail in re.findall(r"\bdocker(?:\s+--context\s+\S+)?\s+run\s+(.*)", line):
            try:
                tokens = shlex.split(tail)
            except ValueError:
                tokens = tail.split()
            i = 0
            while i < len(tokens):
                token = tokens[i]
                if token in _VALUE_FLAGS:
                    i += 2
                elif token.startswith("-"):
                    i += 1
                else:
                    # A variable names an image the script resolved itself (the engine image).
                    if not token.startswith("$"):
                        images.add(token)
                    break
    return images


def base_compose_images() -> set[str]:
    names: set[str] = set()
    for line in _lines("docker-compose.yml"):
        m = re.match(r"^\s*image:\s*(\S+)", line)
        if m:
            names.add(re.split(r"[:@$]", m.group(1).strip("\"'"), maxsplit=1)[0])
    return names


def _allowed(image: str, owned: set[str]) -> bool:
    return "@sha256:" in image or re.split(r"[:@]", image, maxsplit=1)[0] in owned


def test_every_image_a_shipped_script_runs_is_one_the_install_has_or_is_pinned():
    owned = base_compose_images()
    assert owned, "no image read from docker-compose.yml: the pattern is wrong"
    found: dict[str, set[str]] = {}
    for script in shipped_shell_files():
        for image in images_run_by_name(script):
            if not _allowed(image, owned) and image not in IMAGE_EXEMPTIONS:
                found.setdefault(image, set()).add(script)
    assert not found, f"images an air-gapped install cannot pull: {found}"


def test_the_exemption_table_holds_only_images_a_shipped_script_still_runs():
    still_run = set()
    for script in shipped_shell_files():
        still_run |= images_run_by_name(script)
    stale = sorted(set(IMAGE_EXEMPTIONS) - still_run)
    assert not stale, f"delete these rows, nothing runs them any more: {stale}"


@pytest.mark.parametrize(("image", "owner"), sorted(IMAGE_EXEMPTIONS.items()))
def test_every_exemption_names_the_work_item_that_removes_it(image, owner):
    assert owner == "CTR-3", image


def test_an_unlisted_image_without_a_digest_is_refused():
    assert not _allowed("busybox:latest", {"davidamacey/opentranscribe-backend"})
    assert _allowed("busybox@sha256:" + "0" * 64, set())
    assert _allowed("postgres:17.12-alpine", {"postgres"})


# Closure 4 (XL-4, row 23, F5): a builder that pins the images it saves to OT_IMAGE_TAG must pin
# the packaged compose file to the same tag, or the package asks for images it never loaded.
WINDOWS_BUILDER = "scripts/build/build-windows-installer.sh"
#: builder -> lane that fixes it. SH-1 moves the loop into scripts/lib/offline-common.sh.
TAG_SYNC_KNOWN_DRIFT = {WINDOWS_BUILDER: "SH-1"}


def tag_sync_gaps(text: str) -> list[str]:
    """Application repositories a builder saves with ``OT_IMAGE_TAG`` but never rewrites in compose."""
    saved = re.findall(
        r'"davidamacey/(opentranscribe-[a-z0-9-]+):\$\{OT_IMAGE_TAG:-latest\}"', text
    )
    loop = re.search(r"for repo in ([^;\n]+)(?:;|\n)\s*do\s*\n\s*sed -i[^\n]*OT_IMAGE_TAG", text)
    rewritten = set(loop.group(1).split()) if loop else set()
    return sorted(set(saved) - rewritten)


def test_every_builder_syncs_the_packaged_compose_to_the_saved_image_tag():
    assert tag_sync_gaps(_linux_builder_text()) == [], "the Linux builder is the control"
    found = {
        builder
        for builder in (OFFLINE_BUILDER, WINDOWS_BUILDER)
        if tag_sync_gaps((ROOT / builder).read_text(encoding="utf-8"))
    }
    assert found == set(TAG_SYNC_KNOWN_DRIFT), (
        "a builder fixed or newly broken: update TAG_SYNC_KNOWN_DRIFT (it can only shrink)"
    )


def _linux_builder_text() -> str:
    return (ROOT / OFFLINE_BUILDER).read_text(encoding="utf-8")


def test_a_builder_that_drops_the_tag_sync_loop_is_reported():
    text = _linux_builder_text()
    assert tag_sync_gaps(text) == []
    planted = text.replace('sed -i "s|davidamacey/${repo}', 'true "s|davidamacey/${repo}')
    assert planted != text
    assert tag_sync_gaps(planted) != []
