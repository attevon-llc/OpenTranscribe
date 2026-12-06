"""This server's speaker detection, served by the engine as a diarization-only job.

For a cloud or BYO transcript (``asr.family = external``, no transcript: engine feature
``jobs.diarize``). The engine reads the ORIGINAL file by object key and decodes it once; the
Python side keeps the words, merges the returned turns into them with ``assign_speakers`` and
owns every database write. The only detector for this server's speakers:
``DiarizationProviderFactory`` refuses the run when ``external`` is switched off in
``engine.engine_families``.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

import numpy as np

from app.core.constants import ENGINE_STREAM_TIMEOUT_S
from app.engine_client.client import get_client
from app.engine_client.errors import EngineError
from app.engine_client.errors import EnginePreconditionError
from app.engine_client.http_auth import engine_secret
from app.engine_client.mapping import job_result_to_raw_inference
from app.engine_client.progress import ProgressThrottle
from app.engine_client.request_builder import EngineJobInputs
from app.engine_client.request_builder import build_job_request
from app.engine_client.stream import consume_job

from .base import DiarizationProvider
from .types import DiarizeConfig
from .types import DiarizeResult
from .types import DiarizeSegment

logger = logging.getLogger(__name__)


class EngineDiarizationProvider(DiarizationProvider):
    """Speaker turns from ``ot-engine``; reads the original media, never a local WAV."""

    # The caller stages no WAV for this provider: the engine decodes the original itself
    # (``rediarize_task`` tests for the class).

    @property
    def provider_name(self) -> str:
        return "ot-engine"

    def supports_speaker_count(self) -> bool:
        """The engine logs and ignores speaker-count hints, as the native sidecar does."""
        return False

    def validate_connection(self) -> tuple[bool, str, float]:
        """Ask the engine for its capacity."""
        start = time.monotonic()
        try:
            get_client().capacity()
        except (EngineError, OSError) as exc:
            return False, f"engine unreachable ({type(exc).__name__})", 0.0
        return True, "engine reachable", (time.monotonic() - start) * 1000

    def diarize(
        self,
        audio_path: str,
        config: DiarizeConfig,
        progress_callback: Callable[[float, str], None] | None = None,
    ) -> DiarizeResult:
        """Run one diarization-only job for the file named by ``config.engine_job``.

        Args:
            audio_path: Unused; the engine reads the original by key.
            config: Carries the file reference and the privacy answers for this file.
            progress_callback: Receives the engine's progress, at most once a second.

        Raises:
            EnginePreconditionError: The caller supplied no file reference.
            EngineError: A typed engine failure (``engine_client.errors``).
        """
        job = config.engine_job
        if job is None:
            raise EnginePreconditionError("engine diarization needs a file reference")
        client = get_client()
        snapshot = {
            "enable_diarization": True,
            "enable_native_embeddings": config.return_centroids,
            "request_gender": config.request_gender,
            "enable_overlap_detection": True,
            "min_speakers": config.min_speakers,
            "max_speakers": config.max_speakers,
            "num_speakers": config.num_speakers,
        }
        request = build_job_request(
            EngineJobInputs(
                job_id=job.job_id,
                file_ref=job.file_ref,
                owner_uuid=job.owner_uuid,
                bucket=job.bucket,
                key=job.key,
                snapshot=snapshot,
                family="external",
                audio_stream_index=job.audio_stream_index,
                declared_duration_s=job.duration_s,
            ),
            secret=engine_secret() or "",
            engine_features=client.capacity(),
        )
        sink = (
            (lambda p, m, _s: progress_callback(p, m)) if progress_callback else (lambda *_a: None)
        )
        result = consume_job(
            client,
            request,
            task_id=job.job_id,
            throttle=ProgressThrottle(sink),
            timeout_s=ENGINE_STREAM_TIMEOUT_S,
            cancelled=lambda _t: False,
            shutting_down=lambda: False,
        )
        return _diarize_result(result, job.job_id, snapshot)


def _diarize_result(result, job_id: str, snapshot: dict) -> DiarizeResult:
    from app.transcription.speaker_assigner import diarize_segments_to_frame

    raw = job_result_to_raw_inference(result, task_id=job_id, config_snapshot=snapshot)
    segments = [
        DiarizeSegment(start=r["start"], end=r["end"], speaker=r["speaker"])
        for r in raw.diarize_records
    ]
    out = DiarizeResult(
        segments=segments,
        num_speakers=len({s.speaker for s in segments}),
        provider_name=raw.diarization_provider or "ot-engine",
        model_name=raw.diarization_model or "",
    )
    out.metadata["diarize_df"] = diarize_segments_to_frame(segments)
    out.metadata["overlap_info"] = raw.overlap_info
    out.metadata["native_embeddings"] = (
        {k: np.asarray(v, dtype=np.float32) for k, v in raw.native_speaker_embeddings.items()}
        if raw.native_speaker_embeddings
        else None
    )
    return out
