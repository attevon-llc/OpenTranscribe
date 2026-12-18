"""Tests for ``scripts/build/generate-roadmap.py``: which milestones read as shipped."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "build" / "generate-roadmap.py"


def _load():
    spec = importlib.util.spec_from_file_location("_generate_roadmap_under_test", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


roadmap = _load()


def _with_tags(monkeypatch: pytest.MonkeyPatch, tags: list[str]) -> None:
    monkeypatch.setattr(
        roadmap.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(stdout="\n".join(tags) + "\n"),
    )


def test_rolled_in_milestones_ship_with_the_tag_they_ride_on(monkeypatch):
    _with_tags(monkeypatch, ["v0.6.1", "v0.7.0"])
    assert roadmap.released_versions() == {"v0.6.1", "v0.7.0", "v0.8.0", "v0.10.0"}


def test_the_rolled_in_milestones_ship_as_v070_not_on_their_own_tags(monkeypatch):
    _with_tags(monkeypatch, ["v0.6.1", "v0.8.0"])
    assert roadmap.released_versions() == {"v0.6.1", "v0.8.0"}


def test_rolled_in_milestones_stay_unshipped_until_their_tag_exists(monkeypatch):
    _with_tags(monkeypatch, ["v0.6.1"])
    assert roadmap.released_versions() == {"v0.6.1"}


def test_missing_git_degrades_to_nothing_shipped(monkeypatch):
    def boom(*a, **k):
        raise subprocess.CalledProcessError(1, "git")

    monkeypatch.setattr(roadmap.subprocess, "run", boom)
    assert roadmap.released_versions() == set()
