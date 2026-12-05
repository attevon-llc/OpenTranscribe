"""The engine's user-facing decode errors are word for word the texts the Python path raises.

``engine/crates/ot-engine-audio/src/errors.rs`` (``pub mod text``) carries the sentences a
file's owner sees when the Rust decoder fails. The Python decoder raises the same causes with
the same words, so the file shows one text whichever decoder met it. The texts are compared as
parsed values (string constants from the Python AST, ``pub const`` literals from the Rust
source), never as source substrings: Python splits a long sentence over adjacent literals and
a substring match fails on the line wrap alone.

This is the one check of that parity; the Rust side has no test of it.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from app.services.error_categorization_service import CORRUPTED_MEDIA_MESSAGE
from app.services.error_categorization_service import NO_AUDIO_TRACKS_MESSAGE

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[3]
_RUST_ERRORS = _REPO / "engine/crates/ot-engine-audio/src/errors.rs"
_PROCESSOR = _REPO / "backend/app/tasks/transcription/audio_processor.py"
_CATEGORIZER = _REPO / "backend/app/services/error_categorization_service.py"
_TRACK = _REPO / "backend/app/api/endpoints/files/audio_track.py"
_PINNED = _REPO / "backend/tests/unit/test_audio_processor_error_messages.py"

_RUST_CONST = re.compile(r'pub const (\w+): &str =\s*"((?:[^"\\]|\\.)*)";')
#: Rust texts the Python unit test pins as classifying to a specific reason.
_PINNED_NAMES = ("NO_AUDIO", "CORRUPT", "UNSUPPORTED", "DRM", "GENERIC")


def _rust_texts() -> dict[str, str]:
    source = _RUST_ERRORS.read_text()
    return {name: value for name, value in _RUST_CONST.findall(source)}


def _string_constants(path: Path) -> set[str]:
    """Every string literal in ``path``; the parser has already joined adjacent literals."""
    tree = ast.parse(path.read_text())
    return {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }


def test_the_rust_table_was_parsed_whole():
    assert set(_rust_texts()) == {
        "EMPTY",
        "NO_AUDIO",
        "CORRUPT",
        "UNSUPPORTED",
        "DRM",
        "NO_OUTPUT",
        "GENERIC",
        "NO_TRACK_PREFIX",
    }


def test_every_rust_text_is_raised_by_the_python_decoder():
    raised = _string_constants(_PROCESSOR) | _string_constants(_CATEGORIZER)
    missing = {
        name: text
        for name, text in _rust_texts().items()
        if name != "NO_TRACK_PREFIX" and text not in raised
    }
    assert missing == {}


def test_the_shared_constants_are_the_rust_texts():
    texts = _rust_texts()
    assert texts["NO_AUDIO"] == NO_AUDIO_TRACKS_MESSAGE
    assert texts["CORRUPT"] == CORRUPTED_MEDIA_MESSAGE


def test_the_missing_track_sentence_starts_with_the_rust_prefix():
    tree = ast.parse(_TRACK.read_text())
    starts = {
        first.value
        for node in ast.walk(tree)
        if isinstance(node, ast.JoinedStr)
        and node.values
        and isinstance(first := node.values[0], ast.Constant)
        and isinstance(first.value, str)
    }
    assert any(s.startswith(_rust_texts()["NO_TRACK_PREFIX"]) for s in starts)


def test_the_sentences_the_classifier_test_pins_are_the_rust_texts():
    pinned = _string_constants(_PINNED)
    texts = _rust_texts()
    missing = {n: texts[n] for n in _PINNED_NAMES if texts[n] not in pinned}
    assert missing == {}
