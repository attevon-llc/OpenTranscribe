"""Tests for ``scripts/build/generate-readme-badges.py`` on a throwaway git tree."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from tests.unit.tooling._guard_harness import git_tree
from tests.unit.tooling._guard_harness import run_script

_SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "build" / "generate-readme-badges.py"
_PAGES = (
    "developer-guide/architecture",
    "installation/docker-compose",
    "operations/kubernetes",
    "installation/offline-installation",
    "installation/offline-windows-installer",
    "installation/gpu-setup",
)
_FILES = {
    "LICENSE": "licence text\n",
    "README.md": "<div>logo</div>\n\n<!-- BEGIN GENERATED -->\n<!-- END GENERATED -->\n\ntext\n",
    "backend/Dockerfile.prod": "FROM python:3.13-slim-trixie@sha256:abc AS base\n",
    "backend/requirements.txt": "fastapi==0.136.3\n",
    "engine/rust-toolchain.toml": '[toolchain]\nchannel = "1.97.1"\n',
    "frontend/package.json": '{"devDependencies": {"@sveltejs/kit": "^3.4.0"}}\n',
    "deploy/helm/opentranscribe/Chart.yaml": "name: opentranscribe\n",
    ".github/workflows/pre-commit.yml": "name: x\n",
    ".github/workflows/codeql.yml": "name: x\n",
    ".github/workflows/scorecard.yml": "name: x\n",
    "scripts/security/security-scan.sh": (
        '#!/bin/bash\nprintf "backend\\texample/opentranscribe-backend\\n"\n'
    ),
    **{f"docs-site/docs/{page}.md": "# page\n" for page in _PAGES},
}


def _tree(root: Path) -> Path:
    return git_tree(root, dict(_FILES))


def _run(root: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return run_script(_SCRIPT, root, *extra)


def _commit(root: Path) -> None:
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True, capture_output=True)


def _block(root: Path) -> str:
    return (root / "README.md").read_text(encoding="utf-8")


@pytest.mark.unit
def test_check_fails_until_written_then_passes(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    assert _run(root, "--check").returncode == 1
    assert _run(root, "--write").returncode == 0
    assert _run(root, "--check").returncode == 0
    assert _block(root).endswith("<!-- END GENERATED -->\n\ntext\n")


@pytest.mark.unit
def test_static_badges_carry_the_values_parsed_from_their_pins(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    _run(root, "--write")
    text = _block(root)
    assert "img.shields.io/badge/Python-3.13-" in text
    assert "img.shields.io/badge/Rust-1.97.1-" in text
    assert "img.shields.io/badge/SvelteKit-3-" in text
    assert "img.shields.io/badge/FastAPI-0.136-" in text
    assert "img.shields.io/docker/pulls/example/opentranscribe-backend" in text
    assert "img.shields.io/github/v/release/attevon-llc/OpenTranscribe" in text


@pytest.mark.unit
def test_changing_a_pin_makes_the_block_stale(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    _run(root, "--write")
    (root / "engine/rust-toolchain.toml").write_text('[toolchain]\nchannel = "1.98.0"\n')
    _commit(root)
    assert _run(root, "--check").returncode == 1
    _run(root, "--write")
    assert "Rust-1.98.0-" in _block(root)


@pytest.mark.unit
def test_a_missing_link_target_page_fails_the_generator(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    (root / "docs-site/docs/operations/kubernetes.md").unlink()
    _commit(root)
    for flag in ("--check", "--write"):
        result = _run(root, flag)
        assert result.returncode == 2
        assert "operations/kubernetes" in result.stderr


@pytest.mark.unit
def test_no_badge_for_a_workflow_that_does_not_exist(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    (root / ".github/workflows/scorecard.yml").unlink()
    _commit(root)
    assert _run(root, "--write").returncode == 0
    text = _block(root)
    assert "scorecard" not in text.lower()
    assert "workflows/codeql.yml/badge.svg" in text


@pytest.mark.unit
def test_every_link_in_the_block_is_absolute_or_an_existing_file(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    _run(root, "--write")
    targets = re.findall(r'<a href="([^"]+)"', _block(root))
    assert len(targets) >= 12
    for target in targets:
        assert target.startswith("https://") or (root / target).is_file(), target
