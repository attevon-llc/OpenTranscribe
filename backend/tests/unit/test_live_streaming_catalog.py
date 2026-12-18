"""The streaming model rows repeat the engine manifest's sets: repository, revision, sizes and the
licence an acceptance must name. A re-pinned model card changes the licence version, and this
test fails until the row follows, so the settings page never records an acceptance the engine
would not read."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from app.services.local_models import live_streaming_catalog as streaming

pytestmark = pytest.mark.unit

MANIFEST = Path(__file__).resolve().parents[3] / "engine" / "models" / "manifest.toml"


def _sets() -> dict:
    sets: dict = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))["sets"]
    return sets


def test_every_streaming_set_of_the_manifest_has_a_row():
    in_manifest = {name for name, s in _sets().items() if "streaming" in name}
    assert {m.id for m in streaming.STREAMING_MODELS} == in_manifest


@pytest.mark.parametrize("model", streaming.STREAMING_MODELS, ids=lambda m: m.id)
def test_the_row_repeats_its_manifest_set(model):
    model_set = _sets()[model.id]
    assert (model.repo_id, model.revision) == (model_set["repository"], model_set["revision"])
    assert model.approx_bytes == sum(f["size"] for f in model_set["files"])
    acceptance = model_set["acceptance"]
    assert model.acceptance_required
    assert model.licence_id == acceptance["licence_id"]
    assert model.licence_url == acceptance["url"]
    card = next(f for f in model_set["files"] if f["name"] == acceptance["file"])
    assert model.licence_sha256 == card["sha256"]
    assert model.engine_id == model.id
    assert streaming.get(model.id) is model


def test_exactly_one_set_is_multilingual():
    assert [m.multilingual for m in streaming.STREAMING_MODELS] == [False, True]
    assert streaming.get("whisper-small-native") is None
