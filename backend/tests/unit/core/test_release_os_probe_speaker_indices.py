"""The rehearsal's purge probe seeds the speaker index the release actually writes.

Rehearsal run 2 (2026-12-10), upgrade from v0.6.1: "no speaker index accepted the seed documents
(nothing to purge-test)", then two "a document count could not be measured (null)". The probe
looked only at `speakers_v3` / `speakers_v4`; from v0.8.0 the app writes `speakers_v5`, so it
seeded nothing and its decoy id was empty. Runs the REAL probe against a fake OpenSearch client.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

from app.core.embedding_models import get_speaker_index
from app.core.embedding_models import get_speaker_index_v5

PROBE = Path(__file__).resolve().parents[4] / "scripts" / "release-tests" / "lib" / "os-probe.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("os_probe_under_test", PROBE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Indices:
    def __init__(self, existing: set[str], aliases: set[str]) -> None:
        self.existing, self.aliases = existing, aliases

    def exists(self, index: str) -> bool:
        return index in self.existing

    def exists_alias(self, name: str) -> bool:
        return name in self.aliases


class _Client:
    def __init__(self, existing: set[str], aliases: set[str]) -> None:
        self.indices = _Indices(existing, aliases)
        self.written: list[tuple[str, str]] = []

    # Keyword-only, as the probe calls opensearch-py (`index=`, `id=`, `body=`, `refresh=`).
    def exists(self, **kwargs: object) -> bool:
        return False

    def index(self, **kwargs: object) -> None:
        self.written.append((str(kwargs["index"]), str(kwargs["id"])))


@pytest.mark.unit
def test_seed_reaches_the_v5_index_an_upgraded_stack_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = _load()
    alias, v5 = get_speaker_index(), get_speaker_index_v5()
    client = _Client(existing={alias, v5}, aliases={alias})
    monkeypatch.setattr(probe, "_client", lambda: client)

    result = probe._seed_docs("spk-1")

    assert result["seeded"] == [f"{v5}:created"], result
    assert result["decoy"], "a decoy id must be written, or the count probe gets an empty id"
    assert (v5, result["decoy"]) in client.written
    assert all(index != alias for index, _ in client.written), "never write through the alias"
