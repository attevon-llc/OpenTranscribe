"""The Whisper family is served on the engine's native runtime, one switch per model.

Every model faster-whisper 1.2.1 names (``faster_whisper.utils._MODELS``) has a catalog row whose
checkpoint is a pinned manifest set the engine's exporter converts, and is offered while its id
is in ``WHISPER_OFFERED``. CrisperWhisper is served the same way from its authors' checkpoint, a
non-commercial model whose licence is accepted before its set is pulled.
"""

from __future__ import annotations

import importlib.util
import json
import re
import tomllib
from pathlib import Path

import pytest

from app.core import local_asr_catalog as catalog

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
SCRIPT = REPO / "scripts" / "build" / "generate-engine-model-catalog.py"
NATIVE_FILES = {"config.json", "generation_config.json", "tokenizer.json", "model.safetensors"}

#: faster-whisper 1.2.1's ``_MODELS`` keys, read from the package on 2026-12-08; ``large`` and
#: ``turbo`` are its short names of large-v3 and large-v3-turbo.
FASTER_WHISPER_MODELS = (
    "tiny.en",
    "tiny",
    "base.en",
    "base",
    "small.en",
    "small",
    "medium.en",
    "medium",
    "large-v1",
    "large-v2",
    "large-v3",
    "large",
    "distil-large-v2",
    "distil-medium.en",
    "distil-small.en",
    "distil-large-v3",
    "distil-large-v3.5",
    "large-v3-turbo",
    "turbo",
)


@pytest.fixture(scope="module")
def gen():
    spec = importlib.util.spec_from_file_location("generate_engine_model_catalog", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _manifest() -> dict:
    return tomllib.loads((REPO / "engine" / "models" / "manifest.toml").read_text("utf-8"))


def test_every_faster_whisper_model_is_offered_on_the_native_runtime():
    offered = {m.id: m for m in catalog.offered_models("self_hosted")}
    for name in FASTER_WHISPER_MODELS:
        model_id = catalog.canonical_id(name)
        assert model_id in offered, name
        row = offered[model_id]
        assert row.runtimes == ("native",) and row.engine_served, name
        assert row.native_source is not None, name
    assert catalog.canonical_id("large") == "large-v3"
    assert catalog.canonical_id("turbo") == "large-v3-turbo"
    assert catalog.DEFAULT_MODEL_ID == "large-v3-turbo"


def test_no_row_names_a_runtime_the_engine_does_not_have():
    runtimes = {r for row in catalog.LOCAL_ASR_MODELS for r in row.runtimes}
    assert runtimes == {"native", "scriptrs"}


def test_crisperwhisper_is_served_natively_to_self_hosted_deployments_only():
    row = catalog.get("nyrahealth/faster_CrisperWhisper")
    assert row is not None
    assert row.runtimes == ("native",) and row.engine_served
    assert row.native_source == (
        "nyralabs/CrisperWhisper",
        "5a513ffabb3429bb61da3521c4e24fbd33ec3e7c",
    )
    assert not row.commercial_use and row.tier == "restricted"
    assert row.acceptance_required and row.licence_sha256 == catalog.CRISPERWHISPER_LICENCE_SHA256
    assert row.id in {m.id for m in catalog.offered_models("self_hosted")}
    assert row.id not in {m.id for m in catalog.offered_models("hosted")}


def test_crisperwhispers_set_carries_its_licence_acceptance():
    section = _manifest()["sets"]["whisper-crisperwhisper-native"]
    assert section["license"] == "CC-BY-NC-4.0"
    assert section["acceptance"]["file"] == "README.md"
    pinned = {f["name"]: f["sha256"] for f in section["files"]}
    assert pinned["README.md"] == catalog.CRISPERWHISPER_LICENCE_SHA256
    # No tokenizer.json upstream: the exporter builds it from the slow tokenizer's files.
    assert "tokenizer.json" not in pinned
    assert {"vocab.json", "merges.txt", "tokenizer_config.json"} <= set(pinned)


def test_switching_a_model_off_removes_its_runtime_and_nothing_else():
    on = {m.id: m for m in catalog.whisper_rows(catalog.WHISPER_OFFERED)}
    off = {m.id: m for m in catalog.whisper_rows(frozenset())}
    assert set(on) == set(off) == catalog.WHISPER_OFFERED
    for model_id, row in on.items():
        assert not off[model_id].engine_served and off[model_id].runtimes == (), model_id
        repository, revision = row.native_source or ("", "")
        assert re.fullmatch(r"[0-9a-f]{40}", revision), model_id
        assert repository.split("/")[0] in {"openai", "distil-whisper"}, model_id
        assert (row.id, row.repo_id, row.revision, row.recommended_for) == (
            off[model_id].id,
            off[model_id].repo_id,
            off[model_id].revision,
            off[model_id].recommended_for,
        )


@pytest.mark.parametrize(
    "model_id",
    [
        "distil-large-v3.5",
        "distil-large-v3",
        "distil-large-v2",
        "distil-medium.en",
        "distil-small.en",
    ],
)
def test_the_distil_builds_are_english_only_mit_models(model_id):
    row = catalog.get(model_id)
    assert row is not None
    assert row.english_only and row.languages == ("en",), model_id
    assert row.tasks == ("transcribe",) and not row.supports_translation
    assert row.licence_id == "MIT" and row.commercial_use
    assert row.native_source is not None
    assert row.native_source[0] == f"distil-whisper/{model_id}"
    assert row.licence_url.endswith(f"distil-whisper/{model_id}")


def test_large_v1_is_exported_from_openai_whisper_large():
    row = catalog.get("large-v1")
    assert row is not None and row.native_source is not None
    assert row.native_source[0] == "openai/whisper-large"
    assert row.licence_url == "https://huggingface.co/openai/whisper-large"


def test_every_offered_row_has_the_set_the_engine_exports_from(gen):
    rows = catalog.whisper_rows(catalog.WHISPER_OFFERED)
    assert gen.manifest_problems(rows, _manifest()) == []
    sets = _manifest()["sets"]
    for row in rows:
        name = f"{row.engine_id}-native"
        pinned = {f["name"] for f in sets[name]["files"]}
        assert pinned >= NATIVE_FILES, (name, NATIVE_FILES - pinned)
        assert sets[name]["optional"] is True, f"{name}: a default install must not pull it"


def test_the_descriptors_give_every_offered_whisper_model_the_native_runtime(gen):
    assert gen.problems() == []
    doc = json.loads((REPO / "engine/config/models.gen.json").read_text("utf-8"))
    by_id = {m["catalog_id"]: m for m in doc["models"]}
    for model_id in catalog.WHISPER_OFFERED:
        assert by_id[model_id]["runtimes"] == ["native"], model_id
    assert by_id["nyrahealth/faster_CrisperWhisper"]["runtimes"] == ["native"]
    staged = {name for name, s in _manifest()["sets"].items() if s.get("optional")}
    assert {f"whisper-{m}-native" for m in catalog.WHISPER_OFFERED} <= staged


def test_the_engine_container_passes_the_class_list_through_bare():
    """`OT_ENGINE__GPU__CLASSES` reaches the engine only when it is set (a bare entry): an `${X:-}`
    default would define it empty and override the operator file's `gpu.classes`. It is how the
    4 GB budget class and a light Whisper are chosen for a measurement."""
    import yaml

    compose = yaml.safe_load((REPO / "docker-compose.yml").read_text("utf-8"))
    env = compose["services"]["ot-engine"]["environment"]
    assert "OT_ENGINE__GPU__CLASSES" in env


def test_every_light_class_names_a_model_the_engine_has_a_descriptor_for():
    """A class whose model has no descriptor starts the engine ready but serving no ASR."""
    described = {
        m["engine_id"]
        for m in json.loads((REPO / "engine/config/models.gen.json").read_text("utf-8"))["models"]
    }
    classes = sorted((REPO / "engine/config/classes").glob("light-*.toml"))
    assert classes
    for path in classes:
        model = tomllib.loads(path.read_text("utf-8"))["models"]["whisper-large-v3-turbo"]["native"]
        assert model["model"] in described, f"{path.name}: no descriptor for {model['model']}"
