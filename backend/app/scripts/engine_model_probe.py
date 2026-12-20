"""Transcribe one clip on the engine with a NAMED model and print the answer as one JSON line.

The engine's OpenAI facade serves Whisper ids only; Parakeet is asked for the way the app asks for
a per-file model, through ``request_builder`` with ``family`` and ``model`` and ``allow_reroute``
off, so the engine serves exactly that model or fails the job (``scripts/bench/engine-asr-runs.py``
does the same for benchmarks). Run it inside the backend container, which shares the engine's
scratch volume:

    python -m app.scripts.engine_model_probe --audio WAV --family parakeet --model parakeet-tdt-0_6b-v2

Prints ``{"text", "asr_model", "asr_provider", "language", "segments", "audio_duration_s"}`` and
exits 0, or prints ``{"error", "status", "reason"}`` with the engine's own text and exits 1.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import uuid
from pathlib import Path
from typing import Any
from typing import Final

from app.core.scratch_paths import resolve_engine_shared_volume_path
from app.engine_client.client import get_client
from app.engine_client.errors import EngineError
from app.engine_client.http_auth import engine_secret
from app.engine_client.mapping import job_result_to_engine_result
from app.engine_client.progress import ProgressThrottle
from app.engine_client.request_builder import EngineJobInputs
from app.engine_client.request_builder import build_job_request
from app.engine_client.stream import consume_job

#: A first call loads the model from disk onto the card.
JOB_TIMEOUT_S: Final = 600.0
#: Diarization and speaker work are not under test: the transcript of the named model is.
SNAPSHOT: Final = {
    "source_language": "en",
    "enable_diarization": False,
    "enable_native_embeddings": False,
    "enable_overlap_detection": False,
}


def transcribe(audio: Path, family: str, model: str) -> dict[str, Any]:
    """Run one job with ``family``/``model`` and no rerouting; return the answer.

    Raises:
        EngineError: The engine refused or failed the job; the message carries its text.
    """
    job_id = str(uuid.uuid4())
    staged = Path(resolve_engine_shared_volume_path()) / f"engine-model-probe-{job_id}.wav"
    staged.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(audio, staged)
    try:
        client = get_client()
        request = build_job_request(
            EngineJobInputs(
                job_id=job_id,
                file_ref=job_id,
                owner_uuid=job_id,
                bucket="",
                key="",
                snapshot=SNAPSHOT,
                family=family,
                model=model,
                allow_reroute=False,
                scratch_path=str(staged),
            ),
            secret=engine_secret() or "",
            engine_features=client.capacity(),
        )
        job = consume_job(
            client,
            request,
            task_id=job_id,
            throttle=ProgressThrottle(lambda *_: None),
            timeout_s=JOB_TIMEOUT_S,
            cancelled=lambda _task_id: False,
            shutting_down=lambda: False,
        )
    finally:
        staged.unlink(missing_ok=True)
    result = job_result_to_engine_result(job, task_id=job_id)
    return {
        "text": " ".join(str(s["text"]).strip() for s in result.segments).strip(),
        "asr_model": job.provenance.asr_model,
        "asr_provider": job.provenance.asr_provider,
        "language": result.language,
        "segments": len(result.segments),
        "audio_duration_s": result.audio_duration_s,
    }


def main(argv: list[str] | None = None) -> int:
    """Print the answer or the engine's error as one JSON line; return the exit code."""
    parser = argparse.ArgumentParser(prog="engine_model_probe", description=__doc__)
    parser.add_argument("--audio", type=Path, required=True)
    parser.add_argument("--family", required=True, choices=("whisper", "parakeet"))
    parser.add_argument("--model", required=True)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(transcribe(args.audio, args.family, args.model)))
    except EngineError as exc:
        print(json.dumps({"error": str(exc), "status": exc.status, "reason": exc.reason}))
        return 1
    return 0


if __name__ == "__main__":
    _code_out = main()
    sys.stdout.flush()
    # Not sys.exit: it would join a worker abandoned on a wedged engine and hang.
    os._exit(_code_out)
