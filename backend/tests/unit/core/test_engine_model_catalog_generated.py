"""``engine/config/models.gen.json`` is generated from the local ASR catalog (#366).

The engine reads its model facts from that file, so it must never drift from
``core/local_asr_catalog``, and the catalog's pinned ``repo_id`` / ``revision`` must agree with
the manifest set of the same ``engine_id`` (``engine/models/manifest.toml``).
"""

from __future__ import annotations

import dataclasses
import importlib.util
import json
import tomllib
from pathlib import Path

import pytest

from app.core import local_asr_catalog as catalog

REPO = Path(__file__).resolve().parents[4]
SCRIPT = REPO / "scripts" / "build" / "generate-engine-model-catalog.py"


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
    # A licence to accept is the manifest set's, so a row that needs one always needs its set.
    unserved = tuple(
        dataclasses.replace(
            m, engine_served=False, native_source=None, acceptance_required=False, licence_sha256=""
        )
        for m in catalog.LOCAL_ASR_MODELS
    )
    assert gen.manifest_problems(unserved, {"sets": {}}) == []


def _turbo() -> catalog.LocalAsrModel:
    return next(m for m in catalog.LOCAL_ASR_MODELS if m.engine_id == "whisper-large-v3-turbo")


def _native_source() -> tuple[str, str]:
    source = _turbo().native_source
    assert source is not None, "large-v3-turbo is served natively"
    return source


def test_a_natively_served_entry_needs_its_native_set(gen):
    turbo = _turbo()
    assert "native" in turbo.runtimes
    found = gen.manifest_problems((turbo,), {"sets": {}})
    assert any("whisper-large-v3-turbo-native" in p for p in found), found
    repository, revision = _native_source()
    native = {"repository": repository, "revision": revision}
    assert (
        gen.manifest_problems((turbo,), {"sets": {"whisper-large-v3-turbo-native": native}}) == []
    )


def test_a_native_set_that_differs_from_the_native_source_fails_the_check(gen):
    turbo = _turbo()
    repository, _ = _native_source()
    sets = {"whisper-large-v3-turbo-native": {"repository": repository, "revision": "0" * 40}}
    found = gen.manifest_problems((turbo,), {"sets": sets})
    assert any("revision" in p and "native source" in p for p in found), found


def test_a_native_set_for_a_model_not_served_natively_fails_the_check(gen):
    turbo = dataclasses.replace(_turbo(), native_source=None)
    sets = {"whisper-large-v3-turbo-native": {"repository": "a/b", "revision": "0" * 40}}
    found = gen.manifest_problems((turbo,), {"sets": sets})
    assert any("does not serve natively" in p for p in found), found


def test_a_matching_set_passes(gen):
    parakeet = dataclasses.replace(_parakeet(), engine_served=True)
    assert gen.manifest_problems((parakeet,), _manifest(parakeet)) == []


def test_engine_served_marks_exactly_the_models_the_engine_configures():
    """The engine serves a catalog model when its config has a ``[models.<engine_id>]`` table
    (``engine/config/defaults.toml``): native Whisper turbo and Parakeet v2, v3 and TDT-CTC 110M
    on scriptrs today.
    ``engine_served`` must say so, no more and no less."""
    defaults = tomllib.loads((REPO / "engine" / "config" / "defaults.toml").read_text("utf-8"))
    configured = set(defaults["models"])
    expected = {m.engine_id for m in catalog.LOCAL_ASR_MODELS if m.engine_id in configured}
    served = {m.engine_id for m in catalog.LOCAL_ASR_MODELS if m.engine_served}
    assert expected == {
        "whisper-large-v3-turbo",
        "parakeet-tdt-0_6b-v2",
        "parakeet-tdt-0_6b-v3",
        "parakeet-tdt-ctc-110m",
    }
    # The other offered Whisper models are served on demand beside turbo's slot
    # ([models.whisper-large-v3-turbo.native.on_demand]).
    on_demand = set(defaults["models"]["whisper-large-v3-turbo"]["native"]["on_demand"])
    assert {f"whisper-{m}" for m in catalog.WHISPER_OFFERED} <= on_demand
    assert served == expected | on_demand


def test_a_natively_served_entry_is_satisfied_by_its_native_set(gen):
    """The engine serves turbo from its ``-native`` set; the CTranslate2 set is not required."""
    turbo = dataclasses.replace(_turbo(), engine_served=True)
    repository, revision = _native_source()
    sets = {"whisper-large-v3-turbo-native": {"repository": repository, "revision": revision}}
    assert gen.manifest_problems((turbo,), {"sets": sets}) == []
