"""The engine selector lists the NVIDIA streaming engine's languages from the model set it serves.

The engine advertises ``live.nvidia_streaming.multilingual`` beside ``live.nvidia_streaming``
while it serves Nemotron 3.5 ASR Streaming; the English set serves English alone. The
multilingual list is the primary subtags of the engine's own locale table
(``engine/crates/ot-engine-server/src/live_stream/languages.rs``), which a test here reads so the
two cannot drift.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.services.live import engine_catalog
from app.services.live import engine_pick
from app.services.live.engine_pick import LiveCapacity

pytestmark = pytest.mark.unit

_ENGINE_TABLE = (
    Path(__file__).resolve().parents[3]
    / "engine/crates/ot-engine-server/src/live_stream/languages.rs"
)


def _streaming_row(monkeypatch, multilingual: bool) -> dict:
    capacity = LiveCapacity(
        engine_id="ot-engine",
        slots_free=1,
        offered=("nvidia_streaming",),
        streaming_multilingual=multilingual,
    )
    monkeypatch.setattr(engine_pick, "read_live_capacity", lambda: capacity)
    rows = {row.engine: row for row in engine_catalog.list_engines()}
    return rows["nvidia_streaming"].model_dump()


def test_the_english_set_lists_english_alone(monkeypatch) -> None:
    assert _streaming_row(monkeypatch, multilingual=False)["languages"] == ["en"]


def test_the_multilingual_set_lists_its_locales_languages(monkeypatch) -> None:
    languages = _streaming_row(monkeypatch, multilingual=True)["languages"]
    for code in ("en", "de", "ja", "zh", "nb", "no", "pt", "uk", "et"):
        assert code in languages, code
    assert "auto" not in languages, "auto is a choice of its own, not a language"
    assert "af" not in languages
    # The card's adaptation-ready locales need fine-tuning before they transcribe.
    for code in ("el", "lt", "lv", "mt", "sl", "he", "th", "nn"):
        assert code not in languages, code


def test_the_multilingual_list_is_the_engine_locale_tables_primaries() -> None:
    source = _ENGINE_TABLE.read_text(encoding="utf-8")
    table = re.search(r"NEMOTRON_35_LOCALES: \[&str; \d+\] = \[(.*?)\];", source, re.DOTALL)
    assert table is not None, "the engine's locale table moved"
    primaries = {tag.split("-")[0] for tag in re.findall(r'"([^"]+)"', table.group(1))}
    aliases = re.search(r"NEMOTRON_35_ALIASES: .*? = \[(.*?)\];", source, re.DOTALL)
    assert aliases is not None, "the engine's alias table moved"
    bare = set(re.findall(r'\("([a-z]+)", "[^"]+"\)', aliases.group(1)))
    assert set(engine_catalog.NEMOTRON_35_STREAMING_LANGUAGES) == primaries | bare
