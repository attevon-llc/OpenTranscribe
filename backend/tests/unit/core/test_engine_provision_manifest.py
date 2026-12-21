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

from app.core import local_asr_catalog as catalog

pytestmark = pytest.mark.unit

ENGINE = Path(__file__).resolve().parents[4] / "engine"


def _manifest() -> dict[str, Any]:
    return tomllib.loads((ENGINE / "models" / "manifest.toml").read_text(encoding="utf-8"))


def _is_url_set(model_set: dict[str, Any]) -> bool:
    """A set fetched from each file's own ``url`` rather than the Hugging Face Hub."""
    return str(model_set.get("source", "hub")) == "url"


def test_every_file_entry_has_a_name_a_size_and_a_sha256_field():
    sets = _manifest()["sets"]
    assert sets, "the manifest lists no model set"
    for name, model_set in sets.items():
        assert model_set["files"], f"set {name} lists no files"
        # A Hub file is addressed by repository/revision/name; a URL set also names each file's
        # own https url (the Rust parser rejects a url on a Hub file and a missing one on a URL file).
        # A Hub file may instead name another repository and its commit (a fine-tune's base model
        # publishes the tokenizer.json the fine-tune does not).
        expected = {"name", "size", "sha256"} | ({"url"} if _is_url_set(model_set) else set())
        for entry in model_set["files"]:
            other_repo = {"repository", "revision"} & set(entry)
            assert set(entry) - other_repo == expected, (name, entry)
            assert other_repo in (set(), {"repository", "revision"}), (name, entry)
            assert isinstance(entry["name"], str) and entry["name"]
            assert isinstance(entry["size"], int) and entry["size"] >= 0
            assert re.fullmatch(r"[0-9a-f]{64}|", entry["sha256"]), (name, entry)
            assert (entry["size"] == 0) == (entry["sha256"] == ""), (
                f"{entry['name']}: a size without a hash or a hash without a size"
            )
            if _is_url_set(model_set):
                assert entry["url"].startswith("https://"), (name, entry)


def test_no_file_is_listed_twice_and_every_hub_revision_is_a_commit():
    sets = _manifest()["sets"]
    duplicated = {
        name: [e["name"] for e in model_set["files"]]
        for name, model_set in sets.items()
        if len({e["name"] for e in model_set["files"]}) != len(model_set["files"])
    }
    assert sets and not duplicated, f"a file is listed twice: {duplicated}"
    hub = {n: s_ for n, s_ in sets.items() if not _is_url_set(s_)}
    movable = [n for n, s_ in hub.items() if not re.fullmatch(r"[0-9a-f]{40}", s_["revision"])]
    assert hub and not movable, f"a branch or tag can move: {movable}"


def test_a_file_from_another_repository_is_pinned_at_a_commit_of_it():
    files = [
        (name, entry)
        for name, model_set in _manifest()["sets"].items()
        for entry in model_set["files"]
        if "repository" in entry
    ]
    assert files, "no file from another repository: this guard would pass on an empty list"
    for name, entry in files:
        assert not _is_url_set(_manifest()["sets"][name]), (name, entry)
        assert re.fullmatch(r"[\w.-]+/[\w.-]+", entry["repository"]), (name, entry)
        assert re.fullmatch(r"[0-9a-f]{40}", entry["revision"]), (name, entry)
        assert entry["size"] > 0 and re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]), (name, entry)


def test_a_url_set_is_immutable_because_every_file_is_pinned_by_size_and_hash():
    """A release tag or a URL can be re-pointed; the bytes cannot change under a pinned sha256.

    So a URL set may name a tag, but only if every file is locked (the rule the Rust parser
    enforces in ``Manifest::validate``). A URL set that carries a commit in the URL gets the same
    guarantee twice.
    """
    url_sets = {n: s_ for n, s_ in _manifest()["sets"].items() if _is_url_set(s_)}
    assert url_sets, "no URL set: this guard would pass on an empty manifest"
    for name, model_set in url_sets.items():
        assert re.fullmatch(r"[A-Za-z0-9._-]+", model_set["revision"]), (
            name,
            model_set["revision"],
        )
        for entry in model_set["files"]:
            assert entry["size"] > 0 and re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]), (
                f"{name}/{entry['name']}: a URL can be re-pointed, so it must be locked"
            )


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


# The model set each live re-decode engine runs on (it re-decodes on the batch model already
# loaded), plus what every live session needs: the VAD for endpointing, speakrs for diarization.
LIVE_ENGINE_SETS = {
    "parakeet": "parakeet-tdt-0_6b-v3",
    "whisper": "whisper-large-v3-turbo-native",
}
LIVE_SESSION_SETS = ("vad", "diar")


def _live_slots() -> dict[str, Any]:
    """The `[live]` table of the built-in defaults: the slots of every GPU profile that sets none."""
    config = tomllib.loads((ENGINE / "config" / "defaults.toml").read_text(encoding="utf-8"))
    live: dict[str, Any] = config["live"]
    return live


def test_the_live_engines_with_slots_are_served_by_sets_provisioning_pulls():
    """A config that gives live no slots, or slots on a model nobody pulls, runs no live session. Live must work on the models a default install
    pulls, so every engine the defaults give slots to runs on a set `models list` names, which is
    every set without an `[acceptance]` table (scripts/ops/download-models.sh pulls exactly those)."""
    live = _live_slots()
    sets = _manifest()["sets"]
    served = [e for e, n in live["max_redecode_sessions"].items() if n > 0]
    assert sorted(served) == sorted(LIVE_ENGINE_SETS), (
        f"the defaults serve live on {served}; a GPU install must serve every re-decode engine"
    )
    for name in [LIVE_ENGINE_SETS[e] for e in served] + list(LIVE_SESSION_SETS):
        assert name in sets, f"live needs model set {name}, which the manifest does not have"
        assert "acceptance" not in sets[name], f"{name} is gated: a default install never pulls it"


STREAMING_SETS = {
    "nemotron-speech-streaming-en-0_6b": "nvidia-open-model-license",
    "nemotron-3_5-asr-streaming-0_6b": "openmdw-1.1",
}


def test_the_parakeet_110m_set_is_optional_and_converted_from_its_nemo_checkpoint():
    """The 110M model is NVIDIA's `.nemo` only, so it is pulled and converted like the streaming
    set, and its CC-BY-4.0 card is an acceptance, which keeps a default install from pulling it
    until the operator accepts the licence. The shipped config serves it from the directory the
    set is converted into, once it is there."""
    model_set = _manifest()["sets"]["parakeet-tdt-ctc-110m"]
    assert model_set["license"] == "CC-BY-4.0"
    assert model_set["acceptance"]["licence_id"] == "cc-by-4.0"
    names = {f["name"] for f in model_set["files"]}
    assert model_set["acceptance"]["file"] in names
    assert {c["name"]: c["kind"] for c in model_set["converted"]} == {
        "vocab.txt": "nemo-tdt-vocab",
        "model.safetensors": "nemo-tdt-weights",
    }
    assert all(c["from"] == ["parakeet-tdt_ctc-110m.nemo"] for c in model_set["converted"])
    models = tomllib.loads((ENGINE / "config" / "defaults.toml").read_text(encoding="utf-8"))[
        "models"
    ]
    assert models["parakeet-tdt-ctc-110m"]["scriptrs"]["dir"] == (
        f"/models/engine/{model_set['dir']}/{model_set['revision']}"
    )


def test_the_streaming_sets_are_gated_and_every_gpu_config_gives_them_slots():
    """`max_streams` is the NVIDIA streaming engine's, on one of two model sets: English
    (NVIDIA Open Model License) or multilingual (OpenMDW-1.1). Each needs its own licence accepted,
    and a GPU deployment accepts and pulls both unless it opts out
    (scripts/lib/streaming-optin.sh); the engine offers the engine only once a set is
    accepted, pulled, converted and verified. The shipped GPU configs give it provisional slots,
    which count only then, so installing a set is all an operator does; the CPU profile, whose
    build has no streaming backend, gives none."""
    streaming = {n: s for n, s in _manifest()["sets"].items() if "streaming" in n}
    assert sorted(streaming) == sorted(STREAMING_SETS)
    for name, licence_id in STREAMING_SETS.items():
        model_set = streaming[name]
        assert model_set["acceptance"]["licence_id"] == licence_id
        names = {f["name"] for f in model_set["files"]}
        assert model_set["acceptance"]["file"] in names
        converted = {c["name"]: c["kind"] for c in model_set["converted"]}
        assert converted == {
            "vocab.txt": "nemo-streaming-vocab",
            "model.safetensors": "nemo-streaming-weights",
        }
    shipped = _live_slots()["max_streams"]
    assert shipped > 0
    for profile in sorted((ENGINE / "config" / "profiles").glob("*.toml")):
        text = tomllib.loads(profile.read_text(encoding="utf-8"))
        slots = text.get("live", {}).get("max_streams", shipped)
        assert (slots == 0) == (profile.stem == "cpu"), profile.name


def test_every_engine_served_catalog_row_has_a_manifest_set():
    """A row the engine serves is provisioned from a set of this manifest: its own, or for a model
    the native runtime serves its `<engine id>-native` set, at the revision the row names. The rows
    a switch would offer (every Whisper model) are held to it before the switch is flipped, so
    flipping it can never list a model nothing provisions."""
    every_whisper = {m.id for m in catalog.whisper_rows(frozenset())}
    offered = {m.id: m for m in (*catalog.LOCAL_ASR_MODELS, *catalog.whisper_rows(every_whisper))}
    served = [m for m in offered.values() if m.engine_served]
    assert served, "no engine-served row: this guard would pass on an empty catalog"
    sets = _manifest()["sets"]
    for model in served:
        if model.native_source is not None:
            repository, revision = model.native_source
            name = f"{model.engine_id}-native"
        else:
            repository, revision, name = model.repo_id, model.revision, model.engine_id
        assert name in sets, (
            f"{model.id} is served by the engine but the manifest has no set {name}"
        )
        assert (sets[name]["repository"], sets[name]["revision"]) == (repository, revision), name
