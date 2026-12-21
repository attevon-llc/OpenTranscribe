"""Contract version and feature checks for ot-engine (``engine/proto/ot_engine/v1/engine.proto``).

proto3 drops fields a receiver does not know, so an engine older than its client would ignore
part of a request and answer as if it had obeyed it (the v0.7.0 sidecar's ``device`` incident,
``app/services/diarization/CLAUDE.md``). The contract closes that with two checks, both here:

* ``check_capacity`` refuses an engine that speaks another contract major and returns the
  features it serves. Call it before the first dispatch and after every reconnect.
* ``stamp_required_features`` works out what a request's populated fields need, refuses the
  request when the engine does not serve one of them, and writes the list into the request. An
  engine that does not know a listed feature answers FAILED_PRECONDITION instead of ignoring the
  field: it cannot see a new field, but it can see a feature name it does not know.

``FIELD_FEATURES`` is the one table from request fields to features. A unit test walks the
proto's descriptor and fails when a request field has no entry, and checks that every feature it
names is in ``ot-engine-proto``'s ``FEATURES``.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final

from google.protobuf.descriptor import FieldDescriptor
from google.protobuf.message import Message

from app.engine_client._gen import engine_pb2 as pb

SUPPORTED_MAJOR: Final = 1

#: Advertised in ``CapacityResponse.features`` by an engine that serves ``/v1/playback/*`` (on-demand
#: HLS). It is not tied to a request field, so it is not in ``FIELD_FEATURES``; it is still a name
#: of ``ot-engine-proto``'s ``FEATURES``, which the engine refuses to advertise otherwise.
PLAYBACK_FEATURE: Final = "playback.v1"

#: A feature name, ``None`` for a field every v1 engine understands, or, for an enum field,
#: one of those per enum value name.
FeatureEntry = str | None | dict[str, str | None]

_PKG = "ot_engine.v1"


def _same(message: str, fields: Iterable[str], feature: str | None) -> dict[str, FeatureEntry]:
    return {f"{_PKG}.{message}.{name}": feature for name in fields}


#: Request field (full proto name) -> the feature populating it needs. A nested message's own
#: entry already covers what is inside it, so its leaves are ``None`` unless one of them adds a
#: capability of its own (``request_gender`` inside ``diarization``).
FIELD_FEATURES: dict[str, FeatureEntry] = {
    **_same(
        "SubmitRequest",
        (
            "job_id",
            "file_ref",
            "source",
            "audio_stream_index",
            "declared_duration_s",
            "asr",
            "priority",
            "fairness_key",
            "deadline_s",
            "required_features",
        ),
        None,
    ),
    f"{_PKG}.SubmitRequest.diarization": "jobs.diarize",
    f"{_PKG}.SubmitRequest.external_transcript": "jobs.external_transcript",
    f"{_PKG}.SubmitRequest.assembly": "jobs.assembly",
    f"{_PKG}.SubmitRequest.return_waveform": "result.waveform",
    # Only `hosted` tightens what the engine does, and an engine that cannot see the field would
    # ignore it, so it needs the feature; `self_hosted` asks for nothing the floor does not.
    f"{_PKG}.SubmitRequest.catalog_profile": {
        "CATALOG_PROFILE_UNSPECIFIED": None,
        "CATALOG_PROFILE_SELF_HOSTED": None,
        "CATALOG_PROFILE_HOSTED": "jobs.catalog_profile",
    },
    **_same("Source", ("s3", "scratch_path", "presigned_url"), None),
    **_same("S3Object", ("bucket", "key", "version_id"), None),
    **_same("TimeSpan", ("start_s", "end_s"), None),
    # A diarization-only job is family EXTERNAL with no transcript; every other family runs ASR.
    f"{_PKG}.AsrOptions.family": {
        "ASR_FAMILY_UNSPECIFIED": None,
        "ASR_FAMILY_AUTO": "jobs.asr",
        "ASR_FAMILY_PARAKEET": "jobs.asr",
        "ASR_FAMILY_WHISPER": "jobs.asr",
        "ASR_FAMILY_EXTERNAL": None,
    },
    **_same(
        "AsrOptions",
        (
            "model",
            "on_unsupported",
            "language",
            "task",
            "beam",
            "batch_class_cap",
            "vad",
            "hotwords",
            "initial_prompt",
            "hallucination_silence_threshold",
            "repetition_penalty",
            "word_timestamps",
        ),
        "jobs.asr",
    ),
    f"{_PKG}.AsrOptions.align_languages": "jobs.align",
    # An engine that cannot see the field would run its slot's model instead of the chosen one.
    f"{_PKG}.AsrOptions.whisper_model": "jobs.asr.whisper_model",
    # Advisory: set only for an engine that advertises it (request_builder), never refused for.
    f"{_PKG}.AsrOptions.deployment_choice": "jobs.asr.deployment_choice",
    **_same(
        "Vad",
        ("enabled", "onset", "offset", "min_silence_ms", "min_speech_ms", "speech_pad_ms"),
        None,
    ),
    **_same(
        "DiarizationOptions",
        (
            "enabled",
            "return_centroids",
            "detect_overlap",
            "overlap_min_duration_s",
        ),
        None,
    ),
    f"{_PKG}.DiarizationOptions.request_gender": "jobs.gender",
    **_same("ExternalTranscript", ("language", "segments"), None),
    **_same("Segment", ("text", "start_s", "end_s", "words"), None),
    **_same("Word", ("word", "start_s", "end_s", "probability"), None),
    f"{_PKG}.AssemblyOptions.mode": {
        "ASSEMBLY_MODE_UNSPECIFIED": None,
        "ASSEMBLY_MODE_RAW": None,
        "ASSEMBLY_MODE_ASSIGNED": "jobs.assembly.assigned",
    },
    **_same("AssemblyOptions", ("boundary",), None),
    **_same(
        "AssemblyOptions", ("deduplicate", "smoothing", "drop_fillers"), "jobs.assembly.assigned"
    ),
    **_same(
        "SmoothingOptions",
        (
            "enabled",
            "max_island_words",
            "max_island_duration_s",
            "min_flank_words",
            "min_silent_gap_s",
            "margin_threshold",
        ),
        None,
    ),
    **_same(
        "BoundaryOptions",
        ("acoustic_recheck_enabled", "acoustic_cosine_margin", "acoustic_max_word_dur_s"),
        None,
    ),
    **_same("EmbedRequest", ("source", "samples_f32le", "items"), "embed.windows"),
    f"{_PKG}.EmbedRequest.request_gender": "embed.gender",
    **_same(
        "EmbedRequest",
        ("audio_stream_index", "priority", "fairness_key", "required_features"),
        None,
    ),
    **_same("EmbedItem", ("item_id", "windows"), None),
    # Cluster: the stream's first chunk carries ClusterOptions, which is what gets stamped; the
    # vectors themselves need nothing a v1 engine could miss.
    **_same("ClusterRequest", ("options", "ids", "vectors_f32le"), None),
    **_same("ClusterOptions", ("dim", "min_raw_cosine"), "speakers.cluster"),
    **_same("ClusterOptions", ("priority", "required_features"), None),
    **_same(
        "RedactRequest",
        (
            "file_ref",
            "source",
            "audio_stream_index",
            "intervals",
            "style",
            "fade_ms",
            "bitrate_kbps",
            "copy_video",
        ),
        "media.redact",
    ),
    f"{_PKG}.RedactRequest.deadline_s": None,
    f"{_PKG}.RedactRequest.required_features": None,
    **_same(
        "AlignRequest", ("source", "audio_stream_index", "span", "text", "language"), "media.align"
    ),
    **_same("AlignRequest", ("priority", "fairness_key", "required_features"), None),
    # Text: each request is one role; its payload needs the role's feature, the admission
    # fields do not (as EmbedRequest).
    **_same("ClassifyRequest", ("model_id", "texts"), "text.classify"),
    **_same("RerankRequest", ("model_id", "query", "passages"), "text.rerank"),
    **_same("EmbedTextRequest", ("model_id", "texts"), "text.embed"),
    **_same(
        "NerRequest",
        ("model_id", "texts", "labels", "threshold", "flat_ner", "multi_label"),
        "text.ner",
    ),
    **_same("DetectPiiRequest", ("texts", "language", "use_ner", "ner_model_id"), "text.pii"),
    **_same("SentencesRequest", ("texts", "language"), "text.sentences"),
    **_same("StemRequest", ("language", "words"), "text.lexical"),
    **_same("StopwordsRequest", ("language",), "text.lexical"),
    **_same("WordTokensRequest", ("texts",), "text.lexical"),
    # Media (the sandboxed ffmpeg child, DR-4): each request is one operation; its payload needs
    # the operation's feature, the deadline does not.
    **_same("ProbeRequest", ("file_ref", "source"), "media.probe"),
    **_same(
        "ThumbnailRequest",
        (
            "file_ref",
            "source",
            "seek_s",
            "sample_fps",
            "candidate_frames",
            "black_percent",
            "max_dimension",
            "quality",
        ),
        "media.thumbnail",
    ),
    # A render's kind names its feature; the fields every kind shares need none of their own.
    **_same("RenderRequest", ("file_ref", "source", "audio_stream_index"), None),
    f"{_PKG}.RenderRequest.bitrate_kbps": "media.rendition",
    f"{_PKG}.RenderRequest.audio_format": {
        "AUDIO_EXPORT_FORMAT_UNSPECIFIED": None,
        "AUDIO_EXPORT_FORMAT_MP3": "media.audio_export",
        "AUDIO_EXPORT_FORMAT_WAV": "media.audio_export",
        "AUDIO_EXPORT_FORMAT_ORIGINAL": "media.audio_export",
        "AUDIO_EXPORT_FORMAT_FLAC": "media.audio_export.flac",
    },
    f"{_PKG}.RenderRequest.subtitle_container": "media.subtitle_mux",
    f"{_PKG}.RenderRequest.subtitles": "media.subtitle_mux",
    f"{_PKG}.RenderRequest.kind": {
        "RENDER_KIND_UNSPECIFIED": None,
        "RENDER_KIND_PLAYBACK_AAC": "media.rendition",
        "RENDER_KIND_WAV_16K_MONO": "media.wav",
        "RENDER_KIND_AUDIO_EXPORT": "media.audio_export",
        "RENDER_KIND_SUBTITLE_MUX": "media.subtitle_mux",
    },
    **_same("StitchRequest", ("parts", "extension"), "media.stitch"),
    **_same("WaveformRequest", ("file_ref", "source", "audio_stream_index"), "media.waveform"),
    **{
        f"{_PKG}.{message}.{name}": None
        for message in (
            "ProbeRequest",
            "ThumbnailRequest",
            "RenderRequest",
            "StitchRequest",
            "WaveformRequest",
        )
        for name in ("deadline_s", "required_features")
    },
    **{
        f"{_PKG}.{message}.{name}": None
        for message in (
            "ClassifyRequest",
            "RerankRequest",
            "EmbedTextRequest",
            "NerRequest",
            "DetectPiiRequest",
            "SentencesRequest",
            "StemRequest",
            "StopwordsRequest",
            "WordTokensRequest",
        )
        for name in ("priority", "fairness_key", "required_features")
    },
}

EngineRequest = (
    pb.SubmitRequest
    | pb.EmbedRequest
    | pb.ClusterRequest
    | pb.ClusterOptions
    | pb.RedactRequest
    | pb.ClassifyRequest
    | pb.RerankRequest
    | pb.EmbedTextRequest
    | pb.NerRequest
    | pb.DetectPiiRequest
    | pb.SentencesRequest
    | pb.StemRequest
    | pb.StopwordsRequest
    | pb.WordTokensRequest
    | pb.ProbeRequest
    | pb.ThumbnailRequest
    | pb.RenderRequest
    | pb.StitchRequest
    | pb.WaveformRequest
)


class ContractMismatchError(RuntimeError):
    """The engine speaks a contract major this client does not."""


class ContractTableError(RuntimeError):
    """A populated request field has no entry in ``FIELD_FEATURES`` (fails closed)."""


class FeatureNotAdvertisedError(RuntimeError):
    """A request needs features the engine does not serve.

    Attributes:
        missing: The features the engine did not advertise.
    """

    def __init__(self, missing: frozenset[str]) -> None:
        """Record the missing features."""
        super().__init__(f"engine does not serve: {', '.join(sorted(missing))}")
        self.missing = missing


def check_capacity(reply: pb.CapacityResponse) -> frozenset[str]:
    """Return the engine's feature set; raise ``ContractMismatchError`` on another major.

    Args:
        reply: The engine's ``AdminService.Capacity`` answer.

    Returns:
        The features the engine serves.

    Raises:
        ContractMismatchError: The reply has no contract version, or another major.
    """
    version = reply.contract_version
    if not reply.HasField("contract_version") or version.major != SUPPORTED_MAJOR:
        raise ContractMismatchError(
            f"engine speaks contract {version.major}.{version.minor}; "
            f"this client speaks {SUPPORTED_MAJOR}.x"
        )
    return frozenset(reply.features)


def required_features(request: EngineRequest) -> list[str]:
    """Features the populated fields of ``request`` need, sorted.

    Args:
        request: Any engine request message (``EngineRequest``).

    Returns:
        The sorted feature names.

    Raises:
        ContractTableError: A populated field has no entry in ``FIELD_FEATURES``.
    """
    found: set[str] = set()
    _collect(request, found)
    return sorted(found)


def stamp_required_features(request: EngineRequest, engine_features: frozenset[str]) -> list[str]:
    """Check ``request`` against what the engine serves and write its ``required_features``.

    Args:
        request: The request about to be sent; its ``required_features`` is replaced.
        engine_features: What ``check_capacity`` returned for the target engine.

    Returns:
        The features written into the request.

    Raises:
        FeatureNotAdvertisedError: The request needs a feature the engine does not list; the
            request is left unchanged.
        ContractTableError: A populated field has no entry in ``FIELD_FEATURES``.
    """
    needed = required_features(request)
    missing = frozenset(needed) - engine_features
    if missing:
        raise FeatureNotAdvertisedError(missing)
    del request.required_features[:]
    request.required_features.extend(needed)
    return needed


def _collect(message: Message, found: set[str]) -> None:
    for field, value in message.ListFields():
        if field.full_name not in FIELD_FEATURES:
            raise ContractTableError(f"no feature entry for {field.full_name}")
        feature = _feature_of(field, value, FIELD_FEATURES[field.full_name])
        if feature is not None:
            found.add(feature)
        if field.message_type is None:
            continue
        items = value if field.is_repeated else [value]
        for item in items:
            _collect(item, found)


def _feature_of(field: FieldDescriptor, value: object, entry: FeatureEntry) -> str | None:
    if not isinstance(entry, dict):
        return entry
    enum_type = field.enum_type
    if enum_type is None or not isinstance(value, int) or value not in enum_type.values_by_number:
        raise ContractTableError(f"{field.full_name}: no per-value entry for {value!r}")
    return entry[enum_type.values_by_number[value].name]
