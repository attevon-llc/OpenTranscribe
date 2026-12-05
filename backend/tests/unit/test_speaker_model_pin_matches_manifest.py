"""The speaker-model pin in Python is the engine's provisioning manifest, never a hand copy.

``core/embedding_models.SPEAKER_EMBEDDING_MODEL`` is what ``speakers_v5`` ``_meta`` records and
what the voiceprint upgrade compares every ``Embed`` reply against. The engine reports its model
as ``<repository>@<revision>`` of the manifest's ``diar`` set (``ot-engine-diar`` ``load.rs``), so
the pin must be exactly that string. A hash may only be pinned once the manifest has locked one.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import pytest

from app.core.embedding_models import SPEAKER_EMBEDDING_MODEL

pytestmark = pytest.mark.unit

MANIFEST = Path(__file__).resolve().parents[3] / "engine" / "models" / "manifest.toml"


def _diar() -> dict[str, Any]:
    diar: dict[str, Any] = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))["sets"]["diar"]
    return diar


def test_the_pinned_revision_is_the_manifests_repository_at_revision():
    diar = _diar()
    assert SPEAKER_EMBEDDING_MODEL.model_revision == f"{diar['repository']}@{diar['revision']}"


def test_no_hash_is_pinned_that_the_manifest_has_not_locked():
    hashes = {entry["sha256"] for entry in _diar()["files"] if entry["sha256"]}
    if not hashes:
        assert SPEAKER_EMBEDDING_MODEL.model_sha256 is None, "the manifest has no hash yet"
    else:
        assert SPEAKER_EMBEDDING_MODEL.model_sha256 in hashes | {None}
