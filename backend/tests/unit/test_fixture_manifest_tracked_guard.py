"""Every file a checksum manifest names is tracked by git.

The ``*.bin`` and ``*.safetensors`` rules in ``.gitignore`` silently dropped oracle fixtures
twice (the synthetic Whisper safetensors, then ``gelu/gelu_f16.bin``, fixed in fdf393d8c): the
manifest named the file, the working tree had it, the commit did not, and a fresh checkout failed.
A manifest (``MANIFEST.sha256``, ``*.sha256``, ``SHA256SUMS``) lists ``<hash>  <path>`` lines with
paths relative to the manifest's directory; each must appear in ``git ls-files``.

A manifest that deliberately describes git-ignored data is excluded by NAME in ``_IGNORED_DATA``,
with a reason, never by pattern.
"""

from __future__ import annotations

import functools
import re
import subprocess
from pathlib import Path

_REPO = Path(__file__).resolve().parents[3]
_ROOTS = (
    "engine",
    "backend/tests/fixtures",
    "backend/third_party",
    "docs/benchmark-corpus",
    "docs/benchmark-results",
    "scripts",
)
_SKIP_DIRS = {"node_modules", "target", "venv", ".venv", ".git"}
_LINE = re.compile(r"^[0-9a-fA-F]{64}\s+\*?(?P<path>\S.*)$")

# Manifest (repo-relative) -> why its files are not in git.
_IGNORED_DATA = {
    "backend/third_party/fonts/SHA256SUMS": (
        "pins the upstream Noto font files the Docker image downloads to "
        "/usr/share/fonts/opentranscribe/; the fonts are never committed (NOTICE, OFL.txt only)"
    ),
    "docs/benchmark-corpus/parity_refs.sha256": (
        "hashes of the parity reference files built under benchmark/parity_refs/ in the main "
        "checkout, which is git-ignored by design (v080_opt_wave0_baseline_and_gates_plan.md 3.2)"
    ),
    "docs/benchmark-corpus/parity_refs_karpathy.sha256": (
        "same as parity_refs.sha256, for the hand-labelled Karpathy corpus; the reference files "
        "are git-ignored"
    ),
    "docs/benchmark-results/v080/hyp.sha256": (
        "hashes of ASR hypothesis outputs the benchmark writes at run time; the outputs are "
        "git-ignored by design (v080_opt_wave0_baseline_and_gates_plan.md section 8.5)"
    ),
    "docs/benchmark-results/v080/video_fixtures.sha256": (
        "hashes of large benchmark video fixtures kept off git; "
        "v080_opt_wave0_baseline_and_gates_plan.md section 8.5"
    ),
}


def _tracked() -> set[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=_REPO, check=True, capture_output=True, text=True
    ).stdout
    return {p for p in out.split("\0") if p}


@functools.cache
def _manifests() -> list[Path]:
    found: list[Path] = []
    for root in _ROOTS:
        base = _REPO / root
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if _SKIP_DIRS & set(path.relative_to(_REPO).parts):
                continue
            if path.is_file() and (path.suffix == ".sha256" or path.name == "SHA256SUMS"):
                found.append(path)
    return sorted(found)


def _listed(manifest: Path) -> list[str]:
    rel_dir = manifest.parent.relative_to(_REPO)
    paths = []
    for line in manifest.read_text().splitlines():
        match = _LINE.match(line.strip())
        if match:
            paths.append((rel_dir / match["path"]).as_posix())
    return paths


def test_the_scan_finds_the_known_manifests() -> None:
    names = {m.relative_to(_REPO).as_posix() for m in _manifests()}
    assert "engine/crates/ot-whisper/tests/fixtures/gelu/MANIFEST.sha256" in names
    assert len(names) >= 5


def test_every_ignored_data_exclusion_has_a_reason() -> None:
    assert all(reason.strip() for reason in _IGNORED_DATA.values())


def test_every_file_a_manifest_names_is_tracked() -> None:
    """One test over every manifest: the repo scan runs in the test body, not at collection."""
    tracked = _tracked()
    checked: list[str] = []
    problems: list[str] = []
    for manifest in _manifests():
        rel = manifest.relative_to(_REPO).as_posix()
        if rel in _IGNORED_DATA:
            continue
        checked.append(rel)
        listed = _listed(manifest)
        if not listed:
            problems.append(f"{rel} lists no files; the parser or the manifest is wrong")
            continue
        untracked = [p for p in listed if p not in tracked]
        if untracked:
            problems.append(
                f"{rel} names files git does not track (a .gitignore rule such as *.bin or "
                f"*.safetensors dropped them): {untracked}. `git add -f` them, or add a "
                f"negation to .gitignore."
            )
    assert checked, "no manifest outside _IGNORED_DATA was checked; the scan is vacuous"
    assert not problems, "\n".join(problems)
