"""The engine's user-facing decode errors, and the sentences Python shows for them.

``engine/crates/ot-engine-audio/src/errors.rs`` (``pub mod text``) carries the sentences the
Rust decoder reports when a file fails. The backend shows two of them itself, by the engine's
error reason (``engine_client.errors``: no audio track, unreadable media), and every one must
classify to a specific reason in the error categorizer. The texts are compared as parsed values
(string constants from the Python AST, ``pub const`` literals from the Rust source), never as
source substrings: Python splits a long sentence over adjacent literals and a substring match
fails on the line wrap alone.

This is the one check of that parity; the Rust side has no test of it.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from app.services.transcription.error_categorization_service import CORRUPTED_MEDIA_MESSAGE
from app.services.transcription.error_categorization_service import NO_AUDIO_TRACKS_MESSAGE
from app.services.transcription.error_categorization_service import ErrorCategorizationService
from app.services.transcription.error_categorization_service import UserErrorReason

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[4]
_RUST_ERRORS = _REPO / "engine/crates/ot-engine-audio/src/errors.rs"
_CATEGORIZER = _REPO / "backend/app/services/transcription/error_categorization_service.py"
_TRACK = _REPO / "backend/app/api/endpoints/files/audio_track.py"

#: ``pub`` or a restricted ``pub(crate)``: the crate narrows what no other crate names (RS-4c).
_RUST_CONST = re.compile(r'pub(?:\([\w:]+\))? const (\w+): &str =\s*"((?:[^"\\]|\\.)*)";')
#: Rust texts the Python unit test pins as classifying to a specific reason.
_PINNED_NAMES = ("NO_AUDIO", "CORRUPT", "UNSUPPORTED", "DRM", "GENERIC")


def _rust_texts() -> dict[str, str]:
    source = _RUST_ERRORS.read_text()
    return dict(_RUST_CONST.findall(source))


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


@pytest.mark.parametrize("name", _PINNED_NAMES)
def test_every_sentence_the_engine_can_send_classifies_to_a_specific_reason(name):
    """No input-shaped sentence falls into the generic ``processing_error`` bucket."""
    info = ErrorCategorizationService.get_error_info(_rust_texts()[name])

    assert info["category"] != UserErrorReason.PROCESSING_ERROR.value, name


def test_the_no_audio_and_format_sentences_classify_to_their_own_reasons():
    texts = _rust_texts()

    assert (
        ErrorCategorizationService.get_error_info(texts["NO_AUDIO"])["category"]
        == UserErrorReason.NO_AUDIO_TRACK.value
    )
    assert (
        ErrorCategorizationService.get_error_info(texts["UNSUPPORTED"])["category"]
        == UserErrorReason.FORMAT_ISSUE.value
    )
