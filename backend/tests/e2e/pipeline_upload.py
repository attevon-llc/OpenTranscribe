"""Upload the real-speech clip, wait for the REAL pipeline, and delete it afterwards.

Shared by ``test_full_pipeline_smoke.py`` (opt-in, needs a language model) and
``test_golden_path.py`` (no opt-in, no model). Holds no language-model set-up.

The clip is ``backend/tests/fixtures/media/sample_short.wav`` (10 s of real speech). Never
use the suite's generated ``sample_audio`` sine tone here: the engine finds no speech in it
and the file ends in ``status == "error"``.
"""

from __future__ import annotations

import time
import uuid as uuid_pkg
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
import requests
from conftest import delete_media_file

SAMPLE_WAV = Path(__file__).resolve().parents[1] / "fixtures" / "media" / "sample_short.wav"

UPLOAD_COMPLETE_TIMEOUT_S = 600
REDACTION_WAIT_S = 120


@contextmanager
def transcribed_upload(
    api_session: requests.Session,
    backend_url: str,
    admin_token: str,
    *,
    title: str,
    name_prefix: str,
) -> Iterator[tuple[str, list[dict]]]:
    """Upload the clip, wait until it is completed with segments, delete it on exit.

    Yields:
        ``(file_uuid, segments)`` of the finished file.
    """
    with open(SAMPLE_WAV, "rb") as fh:
        response = api_session.post(
            f"{backend_url}/api/files",
            files={"file": (f"{name_prefix}-{uuid_pkg.uuid4().hex[:8]}.wav", fh, "audio/wav")},
            data={"title": title},
            timeout=60,
        )
    assert response.ok, f"upload was rejected: {response.status_code} {response.text[:300]}"
    file_uuid = str(response.json()["uuid"])

    deadline = time.time() + UPLOAD_COMPLETE_TIMEOUT_S
    status = None
    try:
        while time.time() < deadline:
            resp = api_session.get(f"{backend_url}/api/files/{file_uuid}", timeout=15)
            if resp.ok:
                status = resp.json().get("status")
                if status == "completed":
                    break
                if status == "error":
                    pytest.fail(
                        f"real pipeline run landed in status=error for {file_uuid}: "
                        f"{resp.json().get('error_message')}"
                    )
            time.sleep(5)
        assert status == "completed", (
            f"upload never reached completed within {UPLOAD_COMPLETE_TIMEOUT_S}s "
            f"(last observed status: {status!r})"
        )

        # "completed" only means transcription/diarization finished: the segments endpoint
        # withholds transcript_segments (redaction_pending: true) until the independent async
        # redaction step also finishes. Poll past that too.
        segments: list[dict] = []
        redaction_deadline = time.time() + REDACTION_WAIT_S
        while time.time() < redaction_deadline:
            segments_resp = api_session.get(
                f"{backend_url}/api/files/{file_uuid}/segments",
                params={"segment_limit": 500},
                timeout=30,
            )
            assert segments_resp.ok, (
                f"could not fetch segments: {segments_resp.status_code} {segments_resp.text[:300]}"
            )
            body = segments_resp.json()
            if not body.get("redaction_pending"):
                segments = body.get("transcript_segments", [])
                break
            time.sleep(3)
        assert segments, (
            "real ASR produced zero transcript segments for a 10s real-speech clip "
            f"(or redaction never finished within {REDACTION_WAIT_S}s) -- the pipeline ran "
            "but this test never saw usable output, which is itself a real failure"
        )
        yield file_uuid, segments
    finally:
        # A file whose follow-on stages still run answers 409; the shared helper waits those
        # out, retries, and falls back to /force.
        delete_media_file(backend_url, admin_token, file_uuid)


def distinctive_word(segments: list[dict]) -> str:
    """Pick a real word (>=5 chars, alphabetic) out of the actual transcript.

    The dialogue is unscripted (see fixtures/media/README.md), so the word is derived from
    what ASR produced, like a user searching for something they heard.
    """
    for segment in segments:
        for word in segment.get("text", "").split():
            cleaned = "".join(ch for ch in word if ch.isalpha())
            if len(cleaned) >= 5:
                return cleaned
    raise AssertionError(f"no word >=5 chars found across {len(segments)} segments")
