"""The client-supplied ``extracted_from_video`` document is stored as-is, so it is bounded.

The browser log-scrapes it from ffmpeg.wasm output and the prepare-upload route writes it to
``media_file.metadata_important`` unchanged. Without a bound, one request stores any amount of
client-chosen JSON on a row that is read on every file view.
"""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from app.schemas.processing_request import MAX_EXTRACTED_METADATA_BYTES
from app.schemas.processing_request import PrepareUploadRequest


def _request(extracted: dict | None) -> PrepareUploadRequest:
    return PrepareUploadRequest(
        filename="clip.m4a",
        file_size=10,
        content_type="audio/mp4",
        extracted_from_video=extracted,
    )


def test_realistic_extracted_metadata_is_accepted() -> None:
    document = {
        "FileName": "clip.mp4",
        "Title": "My Recording",
        "RawMetadata": {"title": "My Recording", "audio_codec": "aac"},
    }

    assert _request(document).extracted_from_video == document


def test_absent_metadata_is_accepted() -> None:
    assert _request(None).extracted_from_video is None


def test_oversized_metadata_is_rejected() -> None:
    document = {"Comment": "x" * (MAX_EXTRACTED_METADATA_BYTES + 1)}

    with pytest.raises(ValidationError, match="extracted_from_video"):
        _request(document)


def test_the_limit_is_on_the_serialized_document_not_one_field() -> None:
    """Many small keys add up to the same storage as one large value."""
    document = {f"k{i}": "v" * 100 for i in range(MAX_EXTRACTED_METADATA_BYTES // 100)}
    assert len(json.dumps(document)) > MAX_EXTRACTED_METADATA_BYTES

    with pytest.raises(ValidationError, match="extracted_from_video"):
        _request(document)
