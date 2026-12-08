"""The light Whisper tier is offered per model, as the light-model measurement decided.

Each light model's checkpoint is a pinned manifest set the engine's exporter converts, and the
catalog row that lets the engine serve it is held to that set, so turning a model on is adding its
id to `LIGHT_WHISPER_OFFERED` and a regeneration. Tiny, base and small are offered; the `.en` builds
and distil-large-v3 are CTranslate2-only rows no list offers; each has an engine descriptor.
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

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "generate-engine-model-catalog.py"
LIGHT_IDS = ("small", "small.en", "base", "base.en", "tiny", "tiny.en")
NATIVE_FILES = {"config.json", "generation_config.json", "tokenizer.json", "model.safetensors"}


@pytest.fixture(scope="module")
def gen():
    spec = importlib.util.spec_from_file_location("generate_engine_model_catalog", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _manifest() -> dict:
    return tomllib.loads((REPO / "engine" / "models" / "manifest.toml").read_text("utf-8"))


ALL_LIGHT = frozenset({*LIGHT_IDS, "distil-large-v3"})
OFFERED_IDS = {"tiny", "base", "small"}


def test_only_the_multilingual_light_sets_are_offered():
    """The measurement decided: tiny, base and small are served; the `.en` builds and
    distil-large-v3 stay CTranslate2-only rows no list offers."""
    assert catalog.LIGHT_WHISPER_OFFERED == OFFERED_IDS
    offered = {m.id for m in catalog.offered_models("self_hosted")}
    assert offered >= OFFERED_IDS
    for model_id in ALL_LIGHT:
        entry = catalog.get(model_id)
        assert entry is not None
        if model_id in OFFERED_IDS:
            assert entry.engine_served and entry.runtimes == ("ct2", "native"), model_id
            assert entry.native_source is not None
            assert entry.native_source[0] == f"openai/whisper-{model_id}"
        else:
            assert model_id not in offered, model_id
            assert not entry.engine_served and entry.native_source is None, model_id
            assert entry.runtimes == ("ct2",), model_id


def test_switching_a_model_on_adds_the_native_runtime_to_the_same_light_row():
    on = {m.id: m for m in catalog.light_whisper_rows(ALL_LIGHT)}
    assert set(on) == ALL_LIGHT
    for model_id in LIGHT_IDS:
        off = {m.id: m for m in catalog.light_whisper_rows(frozenset())}[model_id]
        row = on[model_id]
        assert row.engine_served and row.runtimes == ("ct2", "native"), model_id
        assert not off.engine_served and off.native_source is None, model_id
        assert row.native_source is not None, model_id
        repository, revision = row.native_source
        assert repository == f"openai/whisper-{model_id}", model_id
        assert re.fullmatch(r"[0-9a-f]{40}", revision), model_id
        # Nothing else about the row moves: the offered switch must not change what it is.
        assert (row.id, row.repo_id, row.revision, row.recommended_for) == (
            off.id,
            off.repo_id,
            off.revision,
            off.recommended_for,
        )


def test_distil_large_v3_is_an_english_only_mit_model_in_the_default_weight_class():
    distil = {m.id: m for m in catalog.light_whisper_rows(ALL_LIGHT)}["distil-large-v3"]
    assert distil.english_only and distil.languages == ("en",)
    assert distil.tasks == ("transcribe",) and not distil.supports_translation
    assert distil.licence_id == "MIT" and distil.commercial_use
    assert distil.licence_url.endswith("distil-whisper/distil-large-v3")
    assert distil.native_source is not None
    assert distil.native_source[0] == "distil-whisper/distil-large-v3"
    assert not distil.recommended_for, "a recommendation is the measurement's to give"


def test_every_row_the_switch_would_offer_has_the_set_the_engine_exports_from(gen):
    rows = catalog.light_whisper_rows(ALL_LIGHT)
    assert gen.manifest_problems(rows, _manifest()) == []
    sets = _manifest()["sets"]
    for row in rows:
        name = f"{row.engine_id}-native"
        pinned = {f["name"] for f in sets[name]["files"]}
        assert pinned >= NATIVE_FILES, (name, NATIVE_FILES - pinned)
        assert sets[name]["optional"] is True, f"{name}: a default install must not pull it"


def test_turning_it_on_yields_descriptors_the_engine_reads(gen):
    rows = catalog.light_whisper_rows(ALL_LIGHT)
    standing = tuple(m for m in catalog.LOCAL_ASR_MODELS if m.id not in {r.id for r in rows})
    doc = json.loads(gen.render((*standing, *rows)))
    by_id = {m["catalog_id"]: m for m in doc["models"]}
    assert by_id["distil-large-v3"]["languages"] == ["en"]
    assert by_id["small.en"]["runtimes"] == ["ct2", "native"]


def test_the_sets_of_models_not_offered_yet_do_not_fail_the_descriptor_check(gen):
    """`--check` rejects a `-native` set for a model the catalog does not serve natively, except an
    optional one: the light sets of models not offered sit in the manifest unserved."""
    assert gen.problems() == []
    staged = {name for name, s in _manifest()["sets"].items() if s.get("optional")}
    assert {f"{m.engine_id}-native" for m in catalog.light_whisper_rows(ALL_LIGHT)} == staged
    stray = _manifest()["sets"].copy()
    stray["whisper-small.en-native"] = {
        k: v for k, v in stray["whisper-small.en-native"].items() if k != "optional"
    }
    assert gen.native_problems(tuple(catalog.LOCAL_ASR_MODELS), stray), (
        "an unmarked set with no native row is flagged"
    )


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


def test_distil_large_v3_has_its_row_but_is_not_offered():
    row = catalog.get("distil-large-v3")
    assert row is not None and row.engine_id == "whisper-distil-large-v3"
    assert not row.engine_served and row.native_source is None
    assert "distil-large-v3" not in {m.id for m in catalog.offered_models("self_hosted")}
