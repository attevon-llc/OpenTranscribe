"""``SubmitRequest`` from what the Python side knows about a job.

The frozen ``config_snapshot`` (``EngineConfig.to_snapshot``) already carries every per-job
setting the Python pipeline honours; this module is the one place those settings become the
contract's fields. Two rules from the contract header apply: no database id and no owner
identity crosses the boundary (the owner appears only as the HMAC ``fairness_key``), and a
request never carries a field whose feature the engine did not advertise.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import Any
from typing import Final

from app.core import local_asr_catalog
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.contract import FeatureNotAdvertisedError
from app.engine_client.contract import stamp_required_features
from app.engine_client.errors import EngineFeatureMissingError
from app.engine_client.media import object_source
from app.engine_client.media import scratch_source
from app.services.diarization.boundary_resolver import BoundarySmoothingConfig

logger = logging.getLogger(__name__)

#: ``FairnessKey`` is 16 bytes of the HMAC.
FAIRNESS_KEY_BYTES: Final = 16
#: The feature of ``AsrOptions.align_languages`` (word re-timing by forced alignment).
ALIGN_FEATURE: Final = "jobs.align"

_FAMILIES: Final = {
    "auto": pb.ASR_FAMILY_AUTO,
    "parakeet": pb.ASR_FAMILY_PARAKEET,
    "whisper": pb.ASR_FAMILY_WHISPER,
    "external": pb.ASR_FAMILY_EXTERNAL,
}


#: The engine reads ``AsrOptions.deployment_choice`` and keeps the deployment's chosen model.
DEPLOYMENT_CHOICE_FEATURE = "jobs.asr.deployment_choice"


@dataclass(frozen=True)
class EngineJobInputs:
    """Everything ``build_job_request`` needs; plain values, no database objects."""

    job_id: str
    file_ref: str
    owner_uuid: str
    bucket: str
    key: str
    snapshot: Mapping[str, Any]
    family: str
    #: Engine model id inside the family; empty = the family's default.
    model: str = ""
    #: Engine id of the Whisper a job that names no ``model`` runs whenever the engine routes it
    #: to Whisper (family ``auto`` or ``parakeet``): the deployment's chosen size
    #: (``AsrOptions.whisper_model``). Empty = the engine's slot model.
    whisper_model: str = ""
    #: ``False`` when the user named the model: the engine then fails instead of rerouting.
    allow_reroute: bool = True
    #: The job runs the deployment's chosen model (no model was named for the file): the engine
    #: keeps the model it runs loaded when idle (``AsrOptions.deployment_choice``).
    deployment_choice: bool = False
    audio_stream_index: int | None = None
    declared_duration_s: float | None = None
    priority: pb.Priority = pb.PRIORITY_BULK
    return_waveform: bool = False
    #: Words from a cloud or BYO provider (``external`` with a transcript); ``None`` = none.
    external_segments: Sequence[Mapping[str, Any]] | None = None
    external_language: str = ""
    #: The 16 kHz WAV preprocess staged on the shared scratch volume for an engine that does not
    #: decode the original itself; empty = the engine reads the object at ``bucket``/``key`` through
    #: a presigned URL.
    scratch_path: str = ""
    #: Keep Parakeet's hesitation sounds in the result (``transcription.verbatim_fillers``).
    verbatim_fillers: bool = False
    #: Boundary smoothing of the assigned transcript (``engine.boundary_*``); the defaults are
    #: the engine's own.
    smoothing: BoundarySmoothingConfig = dataclass_field(default_factory=BoundarySmoothingConfig)
    #: The deployment's catalog profile is ``hosted``: the engine holds the job to it as well
    #: (``jobs.catalog_profile``). ``self_hosted`` sends nothing, so the engine's own floor applies.
    hosted_catalog: bool = False


def fairness_key(secret: str, owner_uuid: str) -> bytes:
    """HMAC-SHA256 of the owner's uuid under the deployment secret, truncated to 16 bytes."""
    digest = hmac.new(secret.encode(), owner_uuid.encode(), hashlib.sha256).digest()
    return digest[:FAIRNESS_KEY_BYTES]


def _source(inputs: EngineJobInputs) -> pb.Source:
    """The staged scratch WAV when there is one, else a presigned URL of the object."""
    if inputs.scratch_path:
        return scratch_source(inputs.scratch_path)
    return object_source(inputs.key, bucket=inputs.bucket or None)


def build_job_request(
    inputs: EngineJobInputs, *, secret: str, engine_features: frozenset[str]
) -> pb.SubmitRequest:
    """Build the request and write its ``required_features``.

    Args:
        inputs: The job.
        secret: The deployment's internal secret, which keys the fairness HMAC.
        engine_features: What ``AdminService.Capacity`` advertised.

    Raises:
        EngineFeatureMissingError: A populated field needs a feature the engine does not serve.
    """
    snap = inputs.snapshot
    request = pb.SubmitRequest(
        job_id=inputs.job_id,
        file_ref=inputs.file_ref,
        source=_source(inputs),
        priority=inputs.priority,
        fairness_key=fairness_key(secret, inputs.owner_uuid),
        return_waveform=inputs.return_waveform,
        assembly=_assembly(inputs),
    )
    # A staged scratch WAV is the chosen track already, alone in its file (U-13): naming the
    # original's track N would ask the engine for `0:a:N` of a one-stream WAV.
    if inputs.audio_stream_index is not None and not inputs.scratch_path:
        request.audio_stream_index = inputs.audio_stream_index
    if inputs.declared_duration_s:
        request.declared_duration_s = inputs.declared_duration_s
    if inputs.family == "external":
        # No recognition: with no transcript this is a diarization-only job (`jobs.diarize`).
        request.asr.family = pb.ASR_FAMILY_EXTERNAL
        if inputs.external_segments:
            request.external_transcript.CopyFrom(
                _external(inputs.external_segments, inputs.external_language)
            )
    else:
        request.asr.CopyFrom(_asr(inputs, snap))
        _align(request.asr, snap, engine_features)
        # Advisory: an engine that cannot read it keeps no model, and the job still runs.
        if inputs.deployment_choice and DEPLOYMENT_CHOICE_FEATURE in engine_features:
            request.asr.deployment_choice = True
    request.diarization.CopyFrom(_diarization(snap))
    if inputs.hosted_catalog:
        request.catalog_profile = pb.CATALOG_PROFILE_HOSTED
    try:
        stamp_required_features(request, engine_features)
    except FeatureNotAdvertisedError as exc:
        raise EngineFeatureMissingError(str(exc), status="FAILED_PRECONDITION") from exc
    return request


def translation_available(inputs: EngineJobInputs) -> bool:
    """Whether the model the engine will run for a translation can translate (catalog ``tasks``).

    A named model is judged as itself. With none named (family ``auto``), a translation runs on
    the Whisper the job names in ``whisper_model`` (``family.rs`` row 2), which the engine runs
    and never swaps for another, so that model is judged. Nothing named, or a name outside the
    catalog, is left to the engine to judge.
    """
    entry = local_asr_catalog.find(inputs.model or inputs.whisper_model)
    return entry is None or entry.supports_translation


def _task(inputs: EngineJobInputs) -> pb.AsrTask:
    """Translate only when asked and the model can; otherwise transcribe, as v0.7.0 did.

    The engine refuses a task the model cannot do, which would fail the whole file over a saved
    toggle that outlived a model change.
    """
    if not inputs.snapshot.get("translate_to_english"):
        return pb.ASR_TASK_TRANSCRIBE
    if translation_available(inputs):
        return pb.ASR_TASK_TRANSLATE
    logger.warning(
        "Model %r cannot translate; transcribing job %s instead of translating to English",
        inputs.model or inputs.whisper_model,
        inputs.job_id,
    )
    return pb.ASR_TASK_TRANSCRIBE


def _asr(inputs: EngineJobInputs, snap: Mapping[str, Any]) -> pb.AsrOptions:
    language = snap.get("source_language") or ""
    asr = pb.AsrOptions(
        family=_FAMILIES[inputs.family],
        model=inputs.model,
        whisper_model=inputs.whisper_model,
        on_unsupported=pb.ON_UNSUPPORTED_REROUTE
        if inputs.allow_reroute
        else pb.ON_UNSUPPORTED_FAIL,
        language="" if language == "auto" else language,
        task=_task(inputs),
        beam=int(snap.get("beam_size") or 0),
        hotwords=list(snap.get("vocabulary") or ()),
        vad=_vad(snap),
        word_timestamps=True,
    )
    if snap.get("hallucination_silence_threshold") is not None:
        asr.hallucination_silence_threshold = float(snap["hallucination_silence_threshold"])
    if snap.get("repetition_penalty") is not None:
        asr.repetition_penalty = float(snap["repetition_penalty"])
    return asr


def _align(asr: pb.AsrOptions, snap: Mapping[str, Any], features: frozenset[str]) -> None:
    """Ask for word re-timing when the admin listed languages and the engine serves it.

    Alignment refines Whisper's word times; an engine without an alignment model keeps them, so
    a missing ``jobs.align`` drops the field instead of failing the job.
    """
    languages = list(snap.get("forced_alignment_languages") or ())
    if not languages:
        return
    if ALIGN_FEATURE not in features:
        logger.info("Engine serves no word aligner; keeping Whisper word times for %s", languages)
        return
    asr.align_languages.extend(languages)


def _vad(snap: Mapping[str, Any]) -> pb.Vad:
    vad = pb.Vad(enabled=True)
    if snap.get("vad_threshold") is not None:
        vad.onset = float(snap["vad_threshold"])
    for field, key in (
        ("min_silence_ms", "vad_min_silence_ms"),
        ("min_speech_ms", "vad_min_speech_ms"),
        ("speech_pad_ms", "vad_speech_pad_ms"),
    ):
        if snap.get(key) is not None:
            setattr(vad, field, int(snap[key]))
    return vad


def _diarization(snap: Mapping[str, Any]) -> pb.DiarizationOptions:
    diar = pb.DiarizationOptions(
        enabled=bool(snap.get("enable_diarization", True)),
        return_centroids=bool(snap.get("enable_native_embeddings", False)),
        request_gender=bool(snap.get("request_gender", False)),
        detect_overlap=bool(snap.get("enable_overlap_detection", False)),
    )
    if snap.get("overlap_min_duration") is not None:
        diar.overlap_min_duration_s = float(snap["overlap_min_duration"])
    return diar


def _assembly(inputs: EngineJobInputs) -> pb.AssemblyOptions:
    """``ASSIGNED`` for a job that recognises speech; ``RAW`` for diarization alone.

    A diarization-only job has no transcript to assemble, and its client reads the speaker turns.
    """
    snap = inputs.snapshot
    boundary = pb.BoundaryOptions(
        acoustic_recheck_enabled=bool(snap.get("boundary_acoustic_recheck_enabled", False)),
        acoustic_cosine_margin=float(snap.get("boundary_acoustic_cosine_margin") or 0.0),
        acoustic_max_word_dur_s=float(snap.get("boundary_acoustic_max_word_dur") or 0.0),
    )
    if inputs.family == "external":
        return pb.AssemblyOptions(mode=pb.ASSEMBLY_MODE_RAW, boundary=boundary)
    smoothing = inputs.smoothing
    return pb.AssemblyOptions(
        mode=pb.ASSEMBLY_MODE_ASSIGNED,
        boundary=boundary,
        deduplicate=bool(snap.get("enable_dedup", True)),
        smoothing=pb.SmoothingOptions(
            enabled=smoothing.enabled,
            max_island_words=smoothing.max_island_words,
            max_island_duration_s=smoothing.max_island_duration,
            min_flank_words=smoothing.min_flank_words,
            min_silent_gap_s=smoothing.min_silent_gap,
            margin_threshold=smoothing.margin_threshold,
        ),
        drop_fillers=not inputs.verbatim_fillers,
    )


def _external(segments: Sequence[Mapping[str, Any]], language: str) -> pb.ExternalTranscript:
    return pb.ExternalTranscript(
        language=language,
        segments=[
            pb.Segment(
                text=str(seg.get("text", "")),
                start_s=float(seg["start"]),
                end_s=float(seg["end"]),
                words=[
                    pb.Word(
                        word=str(w["word"]),
                        start_s=float(w["start"]),
                        end_s=float(w["end"]),
                        probability=float(w.get("probability", w.get("score", 1.0))),
                    )
                    for w in seg.get("words") or ()
                ],
            )
            for seg in segments
        ],
    )
