"""Tests for ``scripts/build/generate-acknowledgements.py`` on a throwaway tree."""

from __future__ import annotations

import importlib.util
import json
import shutil
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_SPEC = importlib.util.spec_from_file_location(
    "generate_acknowledgements", _REPO / "scripts" / "build" / "generate-acknowledgements.py"
)
assert _SPEC and _SPEC.loader
gen = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(gen)

_SOURCES = (
    gen.CREDITS,
    gen.PAGE,
    gen.NOTICE,
    gen.LICENCE_CSV,
    gen.CARGO_LICENCES,
    gen.MANIFEST,
    gen.COMPOSE,
    Path("backend/docker/ffmpeg.sh"),
)


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    for rel in _SOURCES:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(_REPO / rel, tmp_path / rel)
    return tmp_path


def test_repository_is_current() -> None:
    assert gen.main(["--check"]) == 0


def test_check_fails_when_a_manifest_licence_changes(
    tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest = tree / gen.MANIFEST
    text = manifest.read_text(encoding="utf-8")
    assert 'license = "CC-BY-4.0"' in text
    manifest.write_text(
        text.replace('license = "CC-BY-4.0"', 'license = "CC-BY-NC-4.0"', 1), encoding="utf-8"
    )

    assert gen.main(["--check", "--root", str(tree)]) == 1
    assert "claims CC-BY-4.0" in capsys.readouterr().err


def test_check_fails_when_a_generated_file_is_stale(tree: Path) -> None:
    page = tree / gen.PAGE
    page.write_text(page.read_text(encoding="utf-8") + "hand edit\n", encoding="utf-8")

    assert gen.main(["--check", "--root", str(tree)]) == 1
    assert gen.main(["--root", str(tree)]) == 0
    assert gen.main(["--check", "--root", str(tree)]) == 0


def test_a_claimed_licence_change_is_caught_in_the_list(tree: Path) -> None:
    path = tree / gen.CREDITS
    entries = json.loads(path.read_text(encoding="utf-8"))
    entries[0]["licence"] = "GPL-3.0-only"
    path.write_text(json.dumps(entries), encoding="utf-8")

    assert gen.main(["--check", "--root", str(tree)]) == 1


def test_malformed_list_is_unusable_input(tree: Path) -> None:
    (tree / gen.CREDITS).write_text('[{"id": "x"}]', encoding="utf-8")

    assert gen.main(["--check", "--root", str(tree)]) == 2
