"""A catalog row the engine does not serve, for the tests of what becomes of such a name.

Every catalog row has a runtime, yet a stored name can still designate a model a deployment does
not serve. ``unserved_model`` switches one served Whisper row (:data:`UNSERVED_MODEL`) off for the
test: no runtime, not engine-served, so it is listed in the catalog and never offered. It patches
``LOCAL_ASR_MODELS`` and ``_BY_ID``, which every catalog function reads when it is called. Opt-in;
nothing autouse.
"""

from __future__ import annotations

import dataclasses

import pytest

from app.core import local_asr_catalog as catalog

#: The row switched off: a multilingual Whisper model that is nobody's default or recommendation.
UNSERVED_MODEL = "large-v1"


@pytest.fixture
def unserved_model(monkeypatch: pytest.MonkeyPatch) -> str:
    """Switch :data:`UNSERVED_MODEL` off for the test and return its id."""
    models = tuple(
        dataclasses.replace(m, engine_served=False, native_source=None, runtimes=())
        if m.id == UNSERVED_MODEL
        else m
        for m in catalog.LOCAL_ASR_MODELS
    )
    monkeypatch.setattr(catalog, "LOCAL_ASR_MODELS", models)
    monkeypatch.setattr(catalog, "_BY_ID", {m.id: m for m in models})
    return UNSERVED_MODEL
