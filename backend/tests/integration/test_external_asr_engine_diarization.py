"""Gate G3: a bring-your-own transcript combined with the engine's diarization.

An ``openai_compatible`` ASR server returns text and word times and NO speakers; the engine,
told ``family=external`` with no transcript (``jobs.diarize``), reads the original media through
a presigned URL of the object and returns speaker turns; ``assign_speakers`` (the one merge) puts them on the
words. Reference for the ASR side: OpenAI "Create transcription"
https://platform.openai.com/docs/api-reference/audio/createTranscription.

Nothing here is scored against a reference: it proves the WIRING end to end on one committed
fixture (``sample_short.wav`` with the word times of ``sample_transcript.json``). The assertions
cannot pass on an empty result: turns must exist, lie inside the clip, and every word must leave
the merge carrying exactly one of the engine's speaker labels. The speaker COUNT is whatever the
engine finds (no cap is applied or asserted here); the engine's diarization accuracy is the
parity gate's job, not this file's.

Needs the stack with the engine and its diarization models; FAILS without one. Pending wave run.

    cd backend && pytest -m integration tests/integration/test_external_asr_engine_diarization.py -v
"""

from __future__ import annotations

import io
import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from app.core.config import settings
from tests.fixtures.engine_store import engine_store_presign

pytestmark = pytest.mark.integration

_MEDIA = Path(__file__).resolve().parents[1] / "fixtures" / "media"
_CLIP_SECONDS = 10.0


def _verbose_json() -> bytes:
    """The fixture transcript as an OpenAI ``verbose_json`` body, speakers stripped."""
    doc = json.loads((_MEDIA / "sample_transcript.json").read_text())
    segments = [
        {"id": i, "start": s["start"], "end": s["end"], "text": s["text"]}
        for i, s in enumerate(doc["segments"])
    ]
    words = [
        {"word": w["word"].strip(), "start": w["start"], "end": w["end"]}
        for s in doc["segments"]
        for w in s["words"]
    ]
    text = " ".join(s["text"].strip() for s in doc["segments"])
    return json.dumps(
        {
            "task": "transcribe",
            "language": "en",
            "duration": _CLIP_SECONDS,
            "text": text,
            "segments": segments,
            "words": words,
        }
    ).encode()


@pytest.fixture
def byo_server():
    """A loopback OpenAI-compatible ASR server; bounded, shut down on exit."""
    body = _verbose_json()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("content-length", 0)))
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)


@pytest.fixture
def staged_media():
    """``sample_short.wav`` in the media bucket under a unique key; removed afterwards."""
    from app.engine_client.client import engine_registered
    from app.services.storage.client import minio_client

    assert engine_registered(), "no engine is registered (OT_ENGINE_INTERNAL_SECRET_FILE)"
    data = (_MEDIA / "sample_short.wav").read_bytes()
    key = f"tests/g3-external-diar/{uuid.uuid4()}.wav"
    minio_client.put_object(
        settings.MEDIA_BUCKET_NAME,
        key,
        io.BytesIO(data),
        length=len(data),
        content_type="audio/wav",
    )
    file_ref = str(uuid.uuid4())
    try:
        yield key, file_ref
    finally:
        from app.engine_client.client import get_client

        minio_client.remove_object(settings.MEDIA_BUCKET_NAME, key)
        get_client().erase_file_state(file_ref)


def test_byo_transcript_plus_engine_diarization_labels_every_word(
    byo_server, staged_media, monkeypatch
):
    # The gate runs on the host network, so the app signs for localhost; the engine fetches only
    # its allow-listed store host (tests/fixtures/engine_store.py).
    monkeypatch.setattr("app.engine_client.media.get_internal_presigned_url", engine_store_presign)
    from app.services.asr.openai_compatible_provider import OpenAICompatibleProvider
    from app.services.asr.types import ASRConfig
    from app.services.diarization.engine_provider import EngineDiarizationProvider
    from app.services.diarization.speaker_assigner import assign_speakers
    from app.services.diarization.speaker_assigner import diarize_segments_to_frame
    from app.services.diarization.types import DiarizeConfig
    from app.services.diarization.types import EngineJobRef

    key, file_ref = staged_media
    monkeypatch.setattr(settings, "ASR_ALLOW_PRIVATE_ENDPOINTS", True)
    asr = OpenAICompatibleProvider(None, "whisper-1", byo_server).transcribe(
        str(_MEDIA / "sample_short.wav"), ASRConfig(language="en")
    )
    assert asr.has_speakers is False, "the BYO server must not supply speakers in this test"
    words_in = [w for s in asr.segments for w in s.words]
    assert len(words_in) > 20

    job = EngineJobRef(
        job_id=str(uuid.uuid4()),
        file_ref=file_ref,
        owner_uuid=str(uuid.uuid4()),
        bucket=settings.MEDIA_BUCKET_NAME,
        key=key,
        duration_s=_CLIP_SECONDS,
    )
    diar = EngineDiarizationProvider().diarize("", DiarizeConfig(engine_job=job))

    assert diar.segments, "the engine returned no speaker turns"
    assert all(0.0 <= t.start < t.end <= _CLIP_SECONDS + 0.5 for t in diar.segments)
    engine_speakers = {t.speaker for t in diar.segments}
    assert diar.num_speakers == len(engine_speakers) >= 1

    merged = assign_speakers(
        diarize_segments_to_frame(diar.segments),
        {
            "segments": [
                {
                    "start": s.start,
                    "end": s.end,
                    "text": s.text,
                    "words": [{"word": w.word, "start": w.start, "end": w.end} for w in s.words],
                }
                for s in asr.segments
            ]
        },
    )

    labelled = [w for s in merged["segments"] for w in s["words"]]
    assert len(labelled) == len(words_in)
    assert {w["speaker"] for w in labelled} <= engine_speakers
    assert all(s["speaker"] in engine_speakers for s in merged["segments"])
