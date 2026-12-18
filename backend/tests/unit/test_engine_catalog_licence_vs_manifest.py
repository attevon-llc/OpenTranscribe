"""The catalog's licence acceptance equals the engine manifest's (D15).

The manifest (``engine/models/manifest.toml``) decides whether a model needs acceptance and which
licence version is current (the pinned sha256 of the file its ``[acceptance]`` table names); the
catalog repeats both for the application and ``generate-engine-model-catalog.py --check`` keeps
them equal.
"""

from __future__ import annotations

import dataclasses
import importlib.util
from pathlib import Path

import pytest

from app.core import local_asr_catalog as catalog

SCRIPT = (
    Path(__file__).resolve().parents[3] / "scripts" / "build" / "generate-engine-model-catalog.py"
)
SHA = "c" * 64


@pytest.fixture(scope="module")
def gen():
    spec = importlib.util.spec_from_file_location("generate_engine_model_catalog", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _model(**over) -> catalog.LocalAsrModel:
    base = catalog.get("parakeet-tdt-0.6b-v3")
    assert base is not None
    return dataclasses.replace(base, **over)


def _sets(model, table=True, sha=SHA) -> dict:
    section: dict = {
        "files": [{"name": "LICENSE", "sha256": sha}, {"name": "w", "sha256": "d" * 64}]
    }
    if table:
        section["acceptance"] = {"licence_id": "x", "file": "LICENSE", "url": "https://e.com"}
    return {model.engine_id: section}


def test_the_shipped_catalog_and_manifest_agree(gen):
    assert [p for p in gen.problems() if "acceptance" in p or "licence" in p] == []


def test_a_gated_catalog_entry_matching_the_manifest_is_clean(gen):
    model = _model(acceptance_required=True, licence_sha256=SHA)
    assert gen.acceptance_problems((model,), _sets(model)) == []


@pytest.mark.parametrize(
    ("over", "table", "sha", "why"),
    [
        ({"acceptance_required": False}, True, SHA, "differs from the manifest"),
        (
            {"acceptance_required": True, "licence_sha256": SHA},
            False,
            SHA,
            "differs from the manifest",
        ),
        ({"acceptance_required": True, "licence_sha256": "e" * 64}, True, SHA, "licence_sha256"),
        ({"acceptance_required": True, "licence_sha256": SHA}, True, "f" * 64, "licence_sha256"),
    ],
)
def test_a_disagreement_is_reported(gen, over, table, sha, why):
    model = _model(**over)
    found = gen.acceptance_problems((model,), _sets(model, table=table, sha=sha))
    assert len(found) == 1 and why in found[0], found
