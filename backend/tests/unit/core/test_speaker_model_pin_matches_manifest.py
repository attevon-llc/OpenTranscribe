"""The speaker-model pin in Python is the engine's manifest and recipe, never a hand copy.

``core/embedding_models.SPEAKER_EMBEDDING_MODEL`` is what ``speakers_v5`` ``_meta`` records and
what the voiceprint upgrade compares every ``Embed`` reply against. The engine reports its model
as ``<repository>@<revision>+<recipe>``: the manifest's ``diar`` set and the voiceprint recipe of
the build (``ot-engine-diar`` ``recipe.rs``, ``VOICEPRINT_RECIPE``), so the pin must be exactly
that string. A hash may only be pinned once the manifest has locked one.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

import pytest

from app.core.embedding_models import SPEAKER_EMBEDDING_MODEL

pytestmark = pytest.mark.unit

ENGINE = Path(__file__).resolve().parents[4] / "engine"
MANIFEST = ENGINE / "models" / "manifest.toml"
RECIPE = ENGINE / "crates" / "ot-engine-diar" / "src" / "recipe.rs"


def _diar() -> dict[str, Any]:
    diar: dict[str, Any] = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))["sets"]["diar"]
    return diar


def _recipe() -> str:
    found = re.search(
        r'^pub const VOICEPRINT_RECIPE: &str = "([^"]+)";$',
        RECIPE.read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    assert found, f"{RECIPE} no longer declares VOICEPRINT_RECIPE"
    return found.group(1)


def test_the_pinned_revision_is_the_manifests_repository_at_revision_plus_the_recipe():
    diar = _diar()
    expected = f"{diar['repository']}@{diar['revision']}+{_recipe()}"
    assert SPEAKER_EMBEDDING_MODEL.model_revision == expected


def test_no_hash_is_pinned_that_the_manifest_has_not_locked():
    hashes = {entry["sha256"] for entry in _diar()["files"] if entry["sha256"]}
    if not hashes:
        assert SPEAKER_EMBEDDING_MODEL.model_sha256 is None, "the manifest has no hash yet"
    else:
        assert SPEAKER_EMBEDDING_MODEL.model_sha256 in hashes | {None}
