"""``engine/models/manifest.toml`` is well-formed and agrees with the engine configuration.

Static: no network and no model files. The Rust test ``engine/crates/ot-engine-server/tests/
models_cli.rs`` checks the same file against the pinned speakrs crate; this one keeps the Python
side honest (the setup scripts and the docs read the same file).
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.unit

ENGINE = Path(__file__).resolve().parents[3] / "engine"


def _manifest() -> dict[str, Any]:
    return tomllib.loads((ENGINE / "models" / "manifest.toml").read_text(encoding="utf-8"))


def test_every_file_entry_has_a_name_a_size_and_a_sha256_field():
    sets = _manifest()["sets"]
    assert sets, "the manifest lists no model set"
    for name, model_set in sets.items():
        assert model_set["files"], f"set {name} lists no files"
        for entry in model_set["files"]:
            assert set(entry) == {"name", "size", "sha256"}, (name, entry)
            assert isinstance(entry["name"], str) and entry["name"]
            assert isinstance(entry["size"], int) and entry["size"] >= 0
            assert re.fullmatch(r"[0-9a-f]{64}|", entry["sha256"]), (name, entry)
            assert (entry["size"] == 0) == (entry["sha256"] == ""), (
                f"{entry['name']}: a size without a hash or a hash without a size"
            )


def test_no_file_is_listed_twice_and_every_revision_is_a_commit():
    sets = _manifest()["sets"]
    duplicated = {
        name: [e["name"] for e in model_set["files"]]
        for name, model_set in sets.items()
        if len({e["name"] for e in model_set["files"]}) != len(model_set["files"])
    }
    assert sets and not duplicated, f"a file is listed twice: {duplicated}"
    movable = [n for n, s_ in sets.items() if not re.fullmatch(r"[0-9a-f]{40}", s_["revision"])]
    assert not movable, f"a branch or tag can move: {movable}"


def test_the_configured_models_directory_is_where_the_set_is_pulled():
    diar = _manifest()["sets"]["diar"]
    config = tomllib.loads((ENGINE / "config" / "defaults.toml").read_text(encoding="utf-8"))
    model = config["models"]["speakrs-community1"]
    assert model["dir"] == f"/models/engine/{diar['dir']}/{diar['revision']}"
    assert model["tune_file"].startswith("/models/engine/")


def test_the_licence_is_recorded_and_the_set_is_ungated():
    diar = _manifest()["sets"]["diar"]
    assert diar["license"] == "CC-BY-4.0"
    assert diar["gated"] is False
    notice = (ENGINE.parent / "NOTICE").read_text(encoding="utf-8")
    assert diar["repository"] in notice and diar["revision"] in notice
