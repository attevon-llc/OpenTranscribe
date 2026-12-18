"""A model whose licence needs a recorded acceptance is neither selectable nor loadable without it."""

from __future__ import annotations

import dataclasses
from typing import Any
from typing import cast

import pytest

from app.core import local_asr_catalog as catalog
from app.core.exceptions import ConflictError
from app.services.local_models import licence_acceptance
from app.services.local_models import licence_acceptance_queries as queries

VERSION = "a" * 64
# The query function is patched, so the session is never touched.
NO_DB = cast(Any, None)


def _gated(required: bool = True) -> catalog.LocalAsrModel:
    base = catalog.get("parakeet-tdt-0.6b-v3")
    assert base is not None
    return dataclasses.replace(
        base, acceptance_required=required, licence_sha256=VERSION if required else ""
    )


def test_without_an_acceptance_on_record_the_model_is_refused_with_409(monkeypatch):
    monkeypatch.setattr(queries, "is_accepted", lambda _db, _model, _sha: False)
    with pytest.raises(ConflictError) as err:
        licence_acceptance.require_accepted(NO_DB, _gated())
    assert err.value.status_code == 409
    detail = err.value.detail
    assert isinstance(detail, dict)
    assert detail["code"] == "licence_not_accepted"


def test_the_acceptance_of_the_current_version_lets_it_through(monkeypatch):
    seen: list[tuple[str, str]] = []

    def accepted(_db, model_id, sha):
        seen.append((model_id, sha))
        return True

    monkeypatch.setattr(queries, "is_accepted", accepted)
    entry = _gated()
    assert licence_acceptance.require_accepted(NO_DB, entry) is entry
    assert seen == [(entry.engine_id, VERSION)]


def test_a_model_that_needs_no_acceptance_is_never_looked_up(monkeypatch):
    def boom(*_a):
        raise AssertionError("no query for a model without a licence to accept")

    monkeypatch.setattr(queries, "is_accepted", boom)
    entry = _gated(required=False)
    assert licence_acceptance.require_accepted(NO_DB, entry) is entry
