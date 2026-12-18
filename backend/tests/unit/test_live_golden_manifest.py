"""A live golden cannot change, or fall behind its generator, without the manifest saying so.

``scripts/bench/live_goldens/manifest.json`` records the sha256 of every golden fixture, of its generator
(which the golden's own header also carries), of the dependency lock, and the container image
digest. These tests are the rule that a golden is only ever changed by regenerating it and
rewriting the manifest.
"""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
GOLDENS = REPO / "scripts" / "bench" / "live_goldens"
FIXTURE_DIRS = [
    REPO / "engine" / "crates" / "ot-engine-vad" / "tests" / "fixtures" / "live",
    REPO / "engine" / "crates" / "ot-engine-live" / "tests" / "fixtures",
]
TIMEOUT_S = 120

sys.path.insert(0, str(GOLDENS))
manifest = importlib.import_module("manifest")


def _manifest() -> dict[str, Any]:
    doc: dict[str, Any] = json.loads((GOLDENS / "manifest.json").read_text())
    return doc


def test_the_committed_manifest_matches_every_golden_generator_and_the_lock():
    assert manifest.problems() == []


def test_the_manifest_check_runs_as_a_command():
    result = subprocess.run(
        [sys.executable, str(GOLDENS / "manifest.py"), "--check"],
        capture_output=True,
        text=True,
        timeout=TIMEOUT_S,
        check=False,
        cwd=REPO,
    )

    assert result.returncode == 0, result.stderr


def test_every_json_fixture_of_the_live_ports_is_in_the_manifest():
    listed = {REPO / g["path"] for g in _manifest()["goldens"]}
    on_disk = {f for d in FIXTURE_DIRS for f in d.rglob("*.json")}

    assert on_disk, "no golden fixtures found: the directories moved"
    assert on_disk <= listed, sorted(p.name for p in on_disk - listed)


def test_a_changed_golden_is_reported(tmp_path, monkeypatch):
    doc = _manifest()
    first = doc["goldens"][0]
    forged = dict(doc, goldens=[dict(first, sha256="0" * 64), *doc["goldens"][1:]])
    forged_manifest = tmp_path / "manifest.json"
    forged_manifest.write_text(json.dumps(forged))
    monkeypatch.setattr(manifest, "MANIFEST", forged_manifest)

    found = manifest.problems()

    assert any(
        first["path"] in line and "changed without a manifest entry" in line for line in found
    )


def test_a_generator_edited_without_regenerating_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(manifest.refs, "sha256_file", lambda _p: "f" * 64)

    found = manifest.problems()

    assert any("different generator" in line for line in found)
