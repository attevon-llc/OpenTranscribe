"""The search embedder's tokenizer comes from the engine's verified set, so offline search works.

An air-gapped install (``HF_HUB_OFFLINE=1``, an empty Hugging Face cache) used to fail every
``Tokenizer.from_pretrained`` call: the provider reported ``unavailable (tokenizer)``, parity never
passed and no file reached the index. The engine already holds the pinned ``tokenizer.json`` in
its verified model set (``engine/models/manifest.toml``, ``engine-provision.json``); these tests
build that layout in a scratch directory and check the backend reads it, refuses a copy the
engine's record does not vouch for, and that the mapping agrees with the manifest.
"""

from __future__ import annotations

import hashlib
import json
import tomllib
from pathlib import Path

import pytest
from huggingface_hub.errors import LocalEntryNotFoundError
from tokenizers import Tokenizer

from app.core.constants import local_models
from app.services.embeddings import truncation

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[4]
_FIXTURE = (
    _REPO / "engine/crates/ot-engine-text/tests/fixtures/tokenizer/tokenizer.json"
).read_bytes()
_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
_SET = "embed-minilm-l6"
_REV = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"


def _provision(root: Path, *, data: bytes = _FIXTURE, recorded: bytes = _FIXTURE) -> str:
    """Write ``<root>/<set>/<rev>/tokenizer.json`` and a record of ``recorded``'s hash."""
    (root / _SET / _REV).mkdir(parents=True)
    (root / _SET / _REV / "tokenizer.json").write_bytes(data)
    digest = hashlib.sha256(recorded).hexdigest()
    marker = {
        "schema": 1,
        "sets": {
            _SET: {
                "revision": _REV,
                "manifest_digest": "0" * 64,
                "verified_at": 1,
                "files": {"tokenizer.json": digest, "model.safetensors": "1" * 64},
            }
        },
    }
    (root / "engine-provision.json").write_text(json.dumps(marker, indent=2))
    return digest


@pytest.fixture
def offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An air-gapped process: Hub offline, empty HF cache, the engine's models root at ``root``."""
    root = tmp_path / "engine"
    root.mkdir()
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hf" / "hub"))
    monkeypatch.setattr(local_models, "ENGINE_MODELS_ROOT", str(root), raising=False)
    return root


def test_offline_load_reads_the_engines_verified_tokenizer(offline: Path) -> None:
    _provision(offline)
    loaded = truncation.load_tokenizer(_MODEL, _REV)
    expected = Tokenizer.from_str(_FIXTURE.decode())
    text = "the team agreed to ship the pricing update next week"
    assert loaded.encode(text).ids == expected.encode(text).ids


def test_offline_load_without_a_revision_uses_the_engines_pinned_one(offline: Path) -> None:
    _provision(offline)
    assert truncation.load_tokenizer(_MODEL, None).get_vocab_size() > 0


def test_offline_tokenizer_hash_is_the_engines_recorded_one(offline: Path) -> None:
    digest = _provision(offline)
    assert truncation.tokenizer_sha256(_MODEL, None) == digest
    assert truncation.tokenizer_sha256(_MODEL, _REV) == digest


def test_a_copy_the_record_does_not_vouch_for_is_not_used(offline: Path) -> None:
    from app.services.embeddings.engine_tokenizer import engine_tokenizer

    _provision(offline, data=_FIXTURE + b" ")
    assert engine_tokenizer(_MODEL, _REV) is None
    # Offline there is nothing else: the failure stays visible, never a silent other tokenizer.
    with pytest.raises(LocalEntryNotFoundError):
        truncation.load_tokenizer(_MODEL, _REV)
    assert truncation.tokenizer_sha256(_MODEL, _REV) is None


@pytest.mark.parametrize(
    ("model", "revision"),
    [(_MODEL, "0" * 40), ("sentence-transformers/all-mpnet-base-v2", None)],
    ids=["other-revision", "model-the-engine-does-not-pin"],
)
def test_another_revision_or_model_is_not_answered_from_the_engine_set(
    offline: Path, model: str, revision: str | None
) -> None:
    from app.services.embeddings.engine_tokenizer import engine_tokenizer

    _provision(offline)
    assert engine_tokenizer(model, revision) is None


def test_no_record_or_an_unreadable_one_is_no_copy(offline: Path) -> None:
    from app.services.embeddings.engine_tokenizer import engine_tokenizer

    assert engine_tokenizer(_MODEL, None) is None
    (offline / "engine-provision.json").write_text("{not json")
    assert engine_tokenizer(_MODEL, None) is None


def test_every_mapped_set_pins_its_model_and_tokenizer_in_the_manifest() -> None:
    from app.services.embeddings.engine_tokenizer import ENGINE_TOKENIZER_SETS

    manifest = tomllib.loads((_REPO / "engine/models/manifest.toml").read_text(encoding="utf-8"))
    assert ENGINE_TOKENIZER_SETS
    for model, set_name in ENGINE_TOKENIZER_SETS.items():
        entry = manifest["sets"][set_name]
        assert entry["repository"] == model, set_name
        # The resolver reads <root>/<set>/<revision>/: the set's dir must be its name.
        assert entry["dir"] == set_name, set_name
        assert "tokenizer.json" in {f["name"] for f in entry["files"]}, set_name


def test_the_default_search_model_is_one_the_engine_pins() -> None:
    from app.core.embedding_models import OPENSEARCH_EMBEDDING_MODELS
    from app.services.embeddings.engine_tokenizer import ENGINE_TOKENIZER_SETS
    from app.services.embeddings.factory import hf_repo_id

    default = next(k for k, v in OPENSEARCH_EMBEDDING_MODELS.items() if v.get("default"))
    assert hf_repo_id(default) in ENGINE_TOKENIZER_SETS
