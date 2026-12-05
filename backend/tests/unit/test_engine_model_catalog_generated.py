"""``engine/config/models.gen.json`` is generated from the local ASR catalog (#366).

The engine reads its model facts from that file, so it must never drift from
``core/local_asr_catalog``, and the catalog's pinned ``repo_id`` / ``revision`` must agree with
the manifest set of the same ``engine_id`` (``engine/models/manifest.toml``).
"""

from __future__ import annotations

import dataclasses
import importlib.util
import json
from pathlib import Path

import pytest

from app.core import local_asr_catalog as catalog

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "generate-engine-model-catalog.py"


@pytest.fixture(scope="module")
def gen():
    spec = importlib.util.spec_from_file_location("generate_engine_model_catalog", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _parakeet() -> catalog.LocalAsrModel:
    entry = catalog.get("parakeet-tdt-0.6b-v3")
    assert entry is not None
    return entry


def _manifest(entry, **over):
    section = {"repository": entry.repo_id, "revision": entry.revision}
    section.update(over)
    return {"sets": {entry.engine_id: section}}


def test_the_committed_file_is_what_the_catalog_generates(gen):
    assert gen.GENERATED.read_text(encoding="utf-8") == gen.render(catalog.LOCAL_ASR_MODELS)


def test_the_output_is_byte_stable_json_of_the_engine_schema(gen):
    text = gen.render(catalog.LOCAL_ASR_MODELS)
    assert text == gen.render(catalog.LOCAL_ASR_MODELS)
    assert text.endswith("\n")
    doc = json.loads(text)
    assert doc["schema"] == "ot-engine-models/v1"
    assert [m["catalog_id"] for m in doc["models"]] == [m.id for m in catalog.LOCAL_ASR_MODELS]
    turbo = doc["models"][0]
    assert turbo["engine_id"] == "whisper-large-v3-turbo"
    assert turbo["languages"] == "whisper-99"
    assert turbo["licence"]["commercial_use"] is True


def test_check_passes_on_the_tree(gen):
    assert gen.problems() == []


def test_a_catalog_changed_in_memory_fails_the_check(gen):
    changed = tuple(
        dataclasses.replace(m, timestamp_grid_ms=40) if m.family == "parakeet" else m
        for m in catalog.LOCAL_ASR_MODELS
    )
    found = gen.problems(models=changed)
    assert any("out of date" in p for p in found)


def test_a_revision_that_differs_from_the_manifest_set_fails_the_check(gen):
    parakeet = _parakeet()
    manifest = _manifest(parakeet, revision="0" * 40)
    found = gen.manifest_problems(catalog.LOCAL_ASR_MODELS, manifest)
    assert any(parakeet.engine_id in p and "revision" in p for p in found)


def test_a_repository_that_differs_from_the_manifest_set_fails_the_check(gen):
    parakeet = _parakeet()
    manifest = _manifest(parakeet, repository="someone/else")
    found = gen.manifest_problems(catalog.LOCAL_ASR_MODELS, manifest)
    assert any(parakeet.engine_id in p and "repository" in p for p in found)


def test_an_engine_served_entry_without_a_set_fails_the_check(gen):
    served = dataclasses.replace(_parakeet(), engine_served=True)
    found = gen.manifest_problems((served,), {"sets": {}})
    assert any(served.engine_id in p and "no manifest set" in p for p in found)


def test_an_entry_the_engine_does_not_serve_yet_needs_no_set(gen):
    assert gen.manifest_problems(catalog.LOCAL_ASR_MODELS, {"sets": {}}) == []


def test_a_matching_set_passes(gen):
    parakeet = dataclasses.replace(_parakeet(), engine_served=True)
    assert gen.manifest_problems((parakeet,), _manifest(parakeet)) == []
