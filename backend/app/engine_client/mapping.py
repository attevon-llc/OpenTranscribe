"""Engine results onto the backend's own types.

``job_result_to_raw_inference`` turns an engine ``JobResult`` into the ``RawInferenceResult`` the
CPU finalize stage already consumes, so everything downstream of the GPU stage keeps working
unchanged. Every value is copied, never recomputed. Speaker centroids are taken by their label:
speakrs can omit a speaker's centroid, so a position in the list says nothing about the speaker.

``ResultAssembler`` rebuilds a ``JobResult`` the engine sent as ordered ``ResultChunk`` events
because its encoding was larger than one message may be.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any
from typing import Final

from google.protobuf.message import DecodeError

from app.core.enums import TranscriptionStage
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.filler_words import drop_fillers
from app.transcription.engine.job import RawInferenceResult

#: The engine's progress stages as the notification card's stages (fetch and decode are the
#: card's "prepare", assembly its "finalize").
PROGRESS_STAGES: Final[Mapping[int, TranscriptionStage]] = MappingProxyType(
    {
        pb.PROGRESS_STAGE_FETCH: TranscriptionStage.PREPARE,
        pb.PROGRESS_STAGE_DECODE: TranscriptionStage.PREPARE,
        pb.PROGRESS_STAGE_TRANSCRIBE: TranscriptionStage.TRANSCRIBE,
        pb.PROGRESS_STAGE_DIARIZE: TranscriptionStage.DIARIZE,
        pb.PROGRESS_STAGE_ASSEMBLE: TranscriptionStage.FINALIZE,
    }
)


def job_result_to_raw_inference(
    result: pb.JobResult,
    *,
    task_id: str,
    config_snapshot: dict[str, Any],
    verbatim_fillers: bool = True,
) -> RawInferenceResult:
    """Map an engine result onto the GPU-stage handoff the finalize stage reads.

    Args:
        result: The engine's result.
        task_id: The Celery task id of the job (the engine's ``job_id``).
        config_snapshot: The frozen configuration the job was submitted with.
        verbatim_fillers: ``False`` drops hesitation sounds ("um", "uh") from a Parakeet result;
            another model's result is never filtered. The default keeps every word, for callers
            whose words are not Parakeet's (a transcript handed in for diarization).

    Returns:
        The handoff. ``audio_path`` is empty because the engine owns the audio; absent planes
        map to the values the pipeline uses for "not produced" (``None`` or ``{}``).
    """
    provenance = result.provenance
    segments = [_segment(seg) for seg in result.segments]
    if not verbatim_fillers and provenance.asr_model.startswith("parakeet"):
        segments = drop_fillers(segments)
    return RawInferenceResult(
        task_id=task_id,
        audio_path="",
        audio_duration_s=result.audio_duration_s,
        language=result.language,
        raw_segments=segments,
        diarize_records=[
            {"start": rec.start_s, "end": rec.end_s, "speaker": rec.speaker}
            for rec in result.diarize_records
        ],
        overlap_info=_overlap(result),
        native_speaker_embeddings={c.label: list(c.vector) for c in result.centroids} or None,
        config_snapshot=config_snapshot,
        stage_timings=dict(result.stage_timings.seconds),
        speaker_gender={
            label: {"label": g.label, "confidence": g.confidence, "windows": g.windows}
            for label, g in result.speaker_gender.items()
        }
        or None,
        diarization_provider=provenance.diarization_provider or None,
        diarization_model=provenance.diarization_model or None,
    )


def _segment(seg: pb.Segment) -> dict[str, Any]:
    return {
        "text": seg.text,
        "start": seg.start_s,
        "end": seg.end_s,
        "words": [
            {"word": w.word, "start": w.start_s, "end": w.end_s, "probability": w.probability}
            for w in seg.words
        ],
    }


def _overlap(result: pb.JobResult) -> dict[str, Any]:
    if not result.HasField("overlap"):
        return {}
    overlap = result.overlap
    return {
        "count": overlap.count,
        "duration": overlap.duration_s,
        "regions": [{"start": r.start_s, "end": r.end_s} for r in overlap.regions],
    }


class ResultChunkError(ValueError):
    """A chunked result arrived broken: a gap, a repeat, too many bytes, or undecodable."""


class ResultAssembler:
    """Reassemble one ``JobResult`` from its ordered ``ResultChunk`` events.

    Chunks must arrive with ``seq`` 0, 1, 2, ... and stop at the one marked ``last``. Anything
    else (a gap, a repeat, a reordering, a chunk after the last, or more than ``max_bytes`` in
    total) raises ``ResultChunkError`` instead of producing a partial result.
    """

    def __init__(self, max_bytes: int) -> None:
        """Create an assembler.

        Args:
            max_bytes: Largest encoded result accepted, the bound on memory held per job.
        """
        self._max_bytes = max_bytes
        self._parts: list[bytes] = []
        self._size = 0
        self._done = False

    def feed(self, chunk: pb.ResultChunk) -> pb.JobResult | None:
        """Add the next chunk.

        Args:
            chunk: The next ``ResultChunk`` of the stream.

        Returns:
            The decoded result once the ``last`` chunk arrived, otherwise ``None``.

        Raises:
            ResultChunkError: The sequence is broken, too large, or does not decode.
        """
        if self._done:
            raise ResultChunkError(f"chunk {chunk.seq} after the last chunk")
        expected = len(self._parts)
        if chunk.seq != expected:
            kind = "repeated or reordered" if chunk.seq < expected else "missing"
            raise ResultChunkError(f"chunk {expected} {kind}: got seq {chunk.seq}")
        self._size += len(chunk.data)
        if self._size > self._max_bytes:
            raise ResultChunkError(f"result exceeds {self._max_bytes} bytes")
        self._parts.append(chunk.data)
        if not chunk.last:
            return None
        self._done = True
        result = pb.JobResult()
        try:
            result.ParseFromString(b"".join(self._parts))
        except DecodeError as exc:
            raise ResultChunkError("reassembled result does not decode") from exc
        return result
