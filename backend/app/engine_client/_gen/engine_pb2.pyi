from google.protobuf.internal import containers as _containers
from google.protobuf.internal import enum_type_wrapper as _enum_type_wrapper
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class Priority(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    PRIORITY_UNSPECIFIED: _ClassVar[Priority]
    PRIORITY_INTERACTIVE: _ClassVar[Priority]
    PRIORITY_BULK: _ClassVar[Priority]
    PRIORITY_BACKFILL: _ClassVar[Priority]

class AsrFamily(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    ASR_FAMILY_UNSPECIFIED: _ClassVar[AsrFamily]
    ASR_FAMILY_AUTO: _ClassVar[AsrFamily]
    ASR_FAMILY_PARAKEET: _ClassVar[AsrFamily]
    ASR_FAMILY_WHISPER: _ClassVar[AsrFamily]
    ASR_FAMILY_EXTERNAL: _ClassVar[AsrFamily]

class OnUnsupported(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    ON_UNSUPPORTED_UNSPECIFIED: _ClassVar[OnUnsupported]
    ON_UNSUPPORTED_REROUTE: _ClassVar[OnUnsupported]
    ON_UNSUPPORTED_FAIL: _ClassVar[OnUnsupported]

class AsrTask(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    ASR_TASK_UNSPECIFIED: _ClassVar[AsrTask]
    ASR_TASK_TRANSCRIBE: _ClassVar[AsrTask]
    ASR_TASK_TRANSLATE: _ClassVar[AsrTask]

class AssemblyMode(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    ASSEMBLY_MODE_UNSPECIFIED: _ClassVar[AssemblyMode]
    ASSEMBLY_MODE_RAW: _ClassVar[AssemblyMode]
    ASSEMBLY_MODE_ASSIGNED: _ClassVar[AssemblyMode]

class ProgressStage(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    PROGRESS_STAGE_UNSPECIFIED: _ClassVar[ProgressStage]
    PROGRESS_STAGE_FETCH: _ClassVar[ProgressStage]
    PROGRESS_STAGE_DECODE: _ClassVar[ProgressStage]
    PROGRESS_STAGE_TRANSCRIBE: _ClassVar[ProgressStage]
    PROGRESS_STAGE_DIARIZE: _ClassVar[ProgressStage]
    PROGRESS_STAGE_ASSEMBLE: _ClassVar[ProgressStage]

class ErrorCode(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    ERROR_CODE_UNSPECIFIED: _ClassVar[ErrorCode]
    ERROR_CODE_INVALID_ARGUMENT: _ClassVar[ErrorCode]
    ERROR_CODE_DEADLINE_EXCEEDED: _ClassVar[ErrorCode]
    ERROR_CODE_RESOURCE_EXHAUSTED: _ClassVar[ErrorCode]
    ERROR_CODE_FAILED_PRECONDITION: _ClassVar[ErrorCode]
    ERROR_CODE_INTERNAL: _ClassVar[ErrorCode]
    ERROR_CODE_UNAVAILABLE: _ClassVar[ErrorCode]

class ErrorReason(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    ERROR_REASON_UNSPECIFIED: _ClassVar[ErrorReason]
    ERROR_REASON_QUEUE_FULL: _ClassVar[ErrorReason]
    ERROR_REASON_AUDIO_BUDGET: _ClassVar[ErrorReason]
    ERROR_REASON_DEVICE_BYTES: _ClassVar[ErrorReason]
    ERROR_REASON_NOT_READY: _ClassVar[ErrorReason]
    ERROR_REASON_DRAINING: _ClassVar[ErrorReason]
    ERROR_REASON_UNKNOWN_FEATURE: _ClassVar[ErrorReason]
    ERROR_REASON_MODEL_REVISION: _ClassVar[ErrorReason]
    ERROR_REASON_MEDIA_UNREADABLE: _ClassVar[ErrorReason]
    ERROR_REASON_NO_AUDIO_TRACK: _ClassVar[ErrorReason]
    ERROR_REASON_DURATION_LIMIT: _ClassVar[ErrorReason]
    ERROR_REASON_GPU_FAULT: _ClassVar[ErrorReason]
    ERROR_REASON_MODEL_NOT_SERVED: _ClassVar[ErrorReason]

class SkipReason(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    SKIP_REASON_UNSPECIFIED: _ClassVar[SkipReason]
    SKIP_REASON_NO_WINDOWS: _ClassVar[SkipReason]
    SKIP_REASON_TOO_SHORT: _ClassVar[SkipReason]
    SKIP_REASON_OUT_OF_RANGE: _ClassVar[SkipReason]

class RedactStyle(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    REDACT_STYLE_UNSPECIFIED: _ClassVar[RedactStyle]
    REDACT_STYLE_MUTE: _ClassVar[RedactStyle]
    REDACT_STYLE_TONE: _ClassVar[RedactStyle]
PRIORITY_UNSPECIFIED: Priority
PRIORITY_INTERACTIVE: Priority
PRIORITY_BULK: Priority
PRIORITY_BACKFILL: Priority
ASR_FAMILY_UNSPECIFIED: AsrFamily
ASR_FAMILY_AUTO: AsrFamily
ASR_FAMILY_PARAKEET: AsrFamily
ASR_FAMILY_WHISPER: AsrFamily
ASR_FAMILY_EXTERNAL: AsrFamily
ON_UNSUPPORTED_UNSPECIFIED: OnUnsupported
ON_UNSUPPORTED_REROUTE: OnUnsupported
ON_UNSUPPORTED_FAIL: OnUnsupported
ASR_TASK_UNSPECIFIED: AsrTask
ASR_TASK_TRANSCRIBE: AsrTask
ASR_TASK_TRANSLATE: AsrTask
ASSEMBLY_MODE_UNSPECIFIED: AssemblyMode
ASSEMBLY_MODE_RAW: AssemblyMode
ASSEMBLY_MODE_ASSIGNED: AssemblyMode
PROGRESS_STAGE_UNSPECIFIED: ProgressStage
PROGRESS_STAGE_FETCH: ProgressStage
PROGRESS_STAGE_DECODE: ProgressStage
PROGRESS_STAGE_TRANSCRIBE: ProgressStage
PROGRESS_STAGE_DIARIZE: ProgressStage
PROGRESS_STAGE_ASSEMBLE: ProgressStage
ERROR_CODE_UNSPECIFIED: ErrorCode
ERROR_CODE_INVALID_ARGUMENT: ErrorCode
ERROR_CODE_DEADLINE_EXCEEDED: ErrorCode
ERROR_CODE_RESOURCE_EXHAUSTED: ErrorCode
ERROR_CODE_FAILED_PRECONDITION: ErrorCode
ERROR_CODE_INTERNAL: ErrorCode
ERROR_CODE_UNAVAILABLE: ErrorCode
ERROR_REASON_UNSPECIFIED: ErrorReason
ERROR_REASON_QUEUE_FULL: ErrorReason
ERROR_REASON_AUDIO_BUDGET: ErrorReason
ERROR_REASON_DEVICE_BYTES: ErrorReason
ERROR_REASON_NOT_READY: ErrorReason
ERROR_REASON_DRAINING: ErrorReason
ERROR_REASON_UNKNOWN_FEATURE: ErrorReason
ERROR_REASON_MODEL_REVISION: ErrorReason
ERROR_REASON_MEDIA_UNREADABLE: ErrorReason
ERROR_REASON_NO_AUDIO_TRACK: ErrorReason
ERROR_REASON_DURATION_LIMIT: ErrorReason
ERROR_REASON_GPU_FAULT: ErrorReason
ERROR_REASON_MODEL_NOT_SERVED: ErrorReason
SKIP_REASON_UNSPECIFIED: SkipReason
SKIP_REASON_NO_WINDOWS: SkipReason
SKIP_REASON_TOO_SHORT: SkipReason
SKIP_REASON_OUT_OF_RANGE: SkipReason
REDACT_STYLE_UNSPECIFIED: RedactStyle
REDACT_STYLE_MUTE: RedactStyle
REDACT_STYLE_TONE: RedactStyle

class S3Object(_message.Message):
    __slots__ = ("bucket", "key", "version_id")
    BUCKET_FIELD_NUMBER: _ClassVar[int]
    KEY_FIELD_NUMBER: _ClassVar[int]
    VERSION_ID_FIELD_NUMBER: _ClassVar[int]
    bucket: str
    key: str
    version_id: str
    def __init__(self, bucket: _Optional[str] = ..., key: _Optional[str] = ..., version_id: _Optional[str] = ...) -> None: ...

class Source(_message.Message):
    __slots__ = ("s3", "scratch_path", "presigned_url")
    S3_FIELD_NUMBER: _ClassVar[int]
    SCRATCH_PATH_FIELD_NUMBER: _ClassVar[int]
    PRESIGNED_URL_FIELD_NUMBER: _ClassVar[int]
    s3: S3Object
    scratch_path: str
    presigned_url: str
    def __init__(self, s3: _Optional[_Union[S3Object, _Mapping]] = ..., scratch_path: _Optional[str] = ..., presigned_url: _Optional[str] = ...) -> None: ...

class TimeSpan(_message.Message):
    __slots__ = ("start_s", "end_s")
    START_S_FIELD_NUMBER: _ClassVar[int]
    END_S_FIELD_NUMBER: _ClassVar[int]
    start_s: float
    end_s: float
    def __init__(self, start_s: _Optional[float] = ..., end_s: _Optional[float] = ...) -> None: ...

class SubmitRequest(_message.Message):
    __slots__ = ("job_id", "file_ref", "source", "audio_stream_index", "declared_duration_s", "asr", "diarization", "external_transcript", "assembly", "priority", "fairness_key", "deadline_s", "required_features", "return_waveform")
    JOB_ID_FIELD_NUMBER: _ClassVar[int]
    FILE_REF_FIELD_NUMBER: _ClassVar[int]
    SOURCE_FIELD_NUMBER: _ClassVar[int]
    AUDIO_STREAM_INDEX_FIELD_NUMBER: _ClassVar[int]
    DECLARED_DURATION_S_FIELD_NUMBER: _ClassVar[int]
    ASR_FIELD_NUMBER: _ClassVar[int]
    DIARIZATION_FIELD_NUMBER: _ClassVar[int]
    EXTERNAL_TRANSCRIPT_FIELD_NUMBER: _ClassVar[int]
    ASSEMBLY_FIELD_NUMBER: _ClassVar[int]
    PRIORITY_FIELD_NUMBER: _ClassVar[int]
    FAIRNESS_KEY_FIELD_NUMBER: _ClassVar[int]
    DEADLINE_S_FIELD_NUMBER: _ClassVar[int]
    REQUIRED_FEATURES_FIELD_NUMBER: _ClassVar[int]
    RETURN_WAVEFORM_FIELD_NUMBER: _ClassVar[int]
    job_id: str
    file_ref: str
    source: Source
    audio_stream_index: int
    declared_duration_s: float
    asr: AsrOptions
    diarization: DiarizationOptions
    external_transcript: ExternalTranscript
    assembly: AssemblyOptions
    priority: Priority
    fairness_key: bytes
    deadline_s: int
    required_features: _containers.RepeatedScalarFieldContainer[str]
    return_waveform: bool
    def __init__(self, job_id: _Optional[str] = ..., file_ref: _Optional[str] = ..., source: _Optional[_Union[Source, _Mapping]] = ..., audio_stream_index: _Optional[int] = ..., declared_duration_s: _Optional[float] = ..., asr: _Optional[_Union[AsrOptions, _Mapping]] = ..., diarization: _Optional[_Union[DiarizationOptions, _Mapping]] = ..., external_transcript: _Optional[_Union[ExternalTranscript, _Mapping]] = ..., assembly: _Optional[_Union[AssemblyOptions, _Mapping]] = ..., priority: _Optional[_Union[Priority, str]] = ..., fairness_key: _Optional[bytes] = ..., deadline_s: _Optional[int] = ..., required_features: _Optional[_Iterable[str]] = ..., return_waveform: _Optional[bool] = ...) -> None: ...

class AsrOptions(_message.Message):
    __slots__ = ("family", "model", "on_unsupported", "language", "task", "beam", "batch_class_cap", "vad", "hotwords", "initial_prompt", "hallucination_silence_threshold", "repetition_penalty", "word_timestamps")
    FAMILY_FIELD_NUMBER: _ClassVar[int]
    MODEL_FIELD_NUMBER: _ClassVar[int]
    ON_UNSUPPORTED_FIELD_NUMBER: _ClassVar[int]
    LANGUAGE_FIELD_NUMBER: _ClassVar[int]
    TASK_FIELD_NUMBER: _ClassVar[int]
    BEAM_FIELD_NUMBER: _ClassVar[int]
    BATCH_CLASS_CAP_FIELD_NUMBER: _ClassVar[int]
    VAD_FIELD_NUMBER: _ClassVar[int]
    HOTWORDS_FIELD_NUMBER: _ClassVar[int]
    INITIAL_PROMPT_FIELD_NUMBER: _ClassVar[int]
    HALLUCINATION_SILENCE_THRESHOLD_FIELD_NUMBER: _ClassVar[int]
    REPETITION_PENALTY_FIELD_NUMBER: _ClassVar[int]
    WORD_TIMESTAMPS_FIELD_NUMBER: _ClassVar[int]
    family: AsrFamily
    model: str
    on_unsupported: OnUnsupported
    language: str
    task: AsrTask
    beam: int
    batch_class_cap: int
    vad: Vad
    hotwords: _containers.RepeatedScalarFieldContainer[str]
    initial_prompt: str
    hallucination_silence_threshold: float
    repetition_penalty: float
    word_timestamps: bool
    def __init__(self, family: _Optional[_Union[AsrFamily, str]] = ..., model: _Optional[str] = ..., on_unsupported: _Optional[_Union[OnUnsupported, str]] = ..., language: _Optional[str] = ..., task: _Optional[_Union[AsrTask, str]] = ..., beam: _Optional[int] = ..., batch_class_cap: _Optional[int] = ..., vad: _Optional[_Union[Vad, _Mapping]] = ..., hotwords: _Optional[_Iterable[str]] = ..., initial_prompt: _Optional[str] = ..., hallucination_silence_threshold: _Optional[float] = ..., repetition_penalty: _Optional[float] = ..., word_timestamps: _Optional[bool] = ...) -> None: ...

class Vad(_message.Message):
    __slots__ = ("enabled", "onset", "offset", "min_silence_ms", "min_speech_ms", "speech_pad_ms")
    ENABLED_FIELD_NUMBER: _ClassVar[int]
    ONSET_FIELD_NUMBER: _ClassVar[int]
    OFFSET_FIELD_NUMBER: _ClassVar[int]
    MIN_SILENCE_MS_FIELD_NUMBER: _ClassVar[int]
    MIN_SPEECH_MS_FIELD_NUMBER: _ClassVar[int]
    SPEECH_PAD_MS_FIELD_NUMBER: _ClassVar[int]
    enabled: bool
    onset: float
    offset: float
    min_silence_ms: int
    min_speech_ms: int
    speech_pad_ms: int
    def __init__(self, enabled: _Optional[bool] = ..., onset: _Optional[float] = ..., offset: _Optional[float] = ..., min_silence_ms: _Optional[int] = ..., min_speech_ms: _Optional[int] = ..., speech_pad_ms: _Optional[int] = ...) -> None: ...

class DiarizationOptions(_message.Message):
    __slots__ = ("enabled", "return_centroids", "request_gender", "min_speakers", "max_speakers", "num_speakers", "detect_overlap", "overlap_min_duration_s")
    ENABLED_FIELD_NUMBER: _ClassVar[int]
    RETURN_CENTROIDS_FIELD_NUMBER: _ClassVar[int]
    REQUEST_GENDER_FIELD_NUMBER: _ClassVar[int]
    MIN_SPEAKERS_FIELD_NUMBER: _ClassVar[int]
    MAX_SPEAKERS_FIELD_NUMBER: _ClassVar[int]
    NUM_SPEAKERS_FIELD_NUMBER: _ClassVar[int]
    DETECT_OVERLAP_FIELD_NUMBER: _ClassVar[int]
    OVERLAP_MIN_DURATION_S_FIELD_NUMBER: _ClassVar[int]
    enabled: bool
    return_centroids: bool
    request_gender: bool
    min_speakers: int
    max_speakers: int
    num_speakers: int
    detect_overlap: bool
    overlap_min_duration_s: float
    def __init__(self, enabled: _Optional[bool] = ..., return_centroids: _Optional[bool] = ..., request_gender: _Optional[bool] = ..., min_speakers: _Optional[int] = ..., max_speakers: _Optional[int] = ..., num_speakers: _Optional[int] = ..., detect_overlap: _Optional[bool] = ..., overlap_min_duration_s: _Optional[float] = ...) -> None: ...

class ExternalTranscript(_message.Message):
    __slots__ = ("language", "segments")
    LANGUAGE_FIELD_NUMBER: _ClassVar[int]
    SEGMENTS_FIELD_NUMBER: _ClassVar[int]
    language: str
    segments: _containers.RepeatedCompositeFieldContainer[Segment]
    def __init__(self, language: _Optional[str] = ..., segments: _Optional[_Iterable[_Union[Segment, _Mapping]]] = ...) -> None: ...

class AssemblyOptions(_message.Message):
    __slots__ = ("mode", "boundary")
    MODE_FIELD_NUMBER: _ClassVar[int]
    BOUNDARY_FIELD_NUMBER: _ClassVar[int]
    mode: AssemblyMode
    boundary: BoundaryOptions
    def __init__(self, mode: _Optional[_Union[AssemblyMode, str]] = ..., boundary: _Optional[_Union[BoundaryOptions, _Mapping]] = ...) -> None: ...

class BoundaryOptions(_message.Message):
    __slots__ = ("acoustic_recheck_enabled", "acoustic_cosine_margin", "acoustic_max_word_dur_s")
    ACOUSTIC_RECHECK_ENABLED_FIELD_NUMBER: _ClassVar[int]
    ACOUSTIC_COSINE_MARGIN_FIELD_NUMBER: _ClassVar[int]
    ACOUSTIC_MAX_WORD_DUR_S_FIELD_NUMBER: _ClassVar[int]
    acoustic_recheck_enabled: bool
    acoustic_cosine_margin: float
    acoustic_max_word_dur_s: float
    def __init__(self, acoustic_recheck_enabled: _Optional[bool] = ..., acoustic_cosine_margin: _Optional[float] = ..., acoustic_max_word_dur_s: _Optional[float] = ...) -> None: ...

class JobEvent(_message.Message):
    __slots__ = ("accepted", "progress", "result", "result_chunk", "error", "cancelled", "redact_result")
    ACCEPTED_FIELD_NUMBER: _ClassVar[int]
    PROGRESS_FIELD_NUMBER: _ClassVar[int]
    RESULT_FIELD_NUMBER: _ClassVar[int]
    RESULT_CHUNK_FIELD_NUMBER: _ClassVar[int]
    ERROR_FIELD_NUMBER: _ClassVar[int]
    CANCELLED_FIELD_NUMBER: _ClassVar[int]
    REDACT_RESULT_FIELD_NUMBER: _ClassVar[int]
    accepted: Accepted
    progress: Progress
    result: JobResult
    result_chunk: ResultChunk
    error: JobError
    cancelled: Cancelled
    redact_result: RedactResult
    def __init__(self, accepted: _Optional[_Union[Accepted, _Mapping]] = ..., progress: _Optional[_Union[Progress, _Mapping]] = ..., result: _Optional[_Union[JobResult, _Mapping]] = ..., result_chunk: _Optional[_Union[ResultChunk, _Mapping]] = ..., error: _Optional[_Union[JobError, _Mapping]] = ..., cancelled: _Optional[_Union[Cancelled, _Mapping]] = ..., redact_result: _Optional[_Union[RedactResult, _Mapping]] = ...) -> None: ...

class SubmitResponse(_message.Message):
    __slots__ = ("event",)
    EVENT_FIELD_NUMBER: _ClassVar[int]
    event: JobEvent
    def __init__(self, event: _Optional[_Union[JobEvent, _Mapping]] = ...) -> None: ...

class GetResponse(_message.Message):
    __slots__ = ("event",)
    EVENT_FIELD_NUMBER: _ClassVar[int]
    event: JobEvent
    def __init__(self, event: _Optional[_Union[JobEvent, _Mapping]] = ...) -> None: ...

class RedactResponse(_message.Message):
    __slots__ = ("event",)
    EVENT_FIELD_NUMBER: _ClassVar[int]
    event: JobEvent
    def __init__(self, event: _Optional[_Union[JobEvent, _Mapping]] = ...) -> None: ...

class Accepted(_message.Message):
    __slots__ = ("queue_position", "reattached")
    QUEUE_POSITION_FIELD_NUMBER: _ClassVar[int]
    REATTACHED_FIELD_NUMBER: _ClassVar[int]
    queue_position: int
    reattached: bool
    def __init__(self, queue_position: _Optional[int] = ..., reattached: _Optional[bool] = ...) -> None: ...

class Progress(_message.Message):
    __slots__ = ("stage", "fraction")
    STAGE_FIELD_NUMBER: _ClassVar[int]
    FRACTION_FIELD_NUMBER: _ClassVar[int]
    stage: ProgressStage
    fraction: float
    def __init__(self, stage: _Optional[_Union[ProgressStage, str]] = ..., fraction: _Optional[float] = ...) -> None: ...

class ResultChunk(_message.Message):
    __slots__ = ("seq", "last", "data")
    SEQ_FIELD_NUMBER: _ClassVar[int]
    LAST_FIELD_NUMBER: _ClassVar[int]
    DATA_FIELD_NUMBER: _ClassVar[int]
    seq: int
    last: bool
    data: bytes
    def __init__(self, seq: _Optional[int] = ..., last: _Optional[bool] = ..., data: _Optional[bytes] = ...) -> None: ...

class JobError(_message.Message):
    __slots__ = ("code", "retryable", "message", "retry_after_ms", "reason")
    CODE_FIELD_NUMBER: _ClassVar[int]
    RETRYABLE_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    RETRY_AFTER_MS_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    code: ErrorCode
    retryable: bool
    message: str
    retry_after_ms: int
    reason: ErrorReason
    def __init__(self, code: _Optional[_Union[ErrorCode, str]] = ..., retryable: _Optional[bool] = ..., message: _Optional[str] = ..., retry_after_ms: _Optional[int] = ..., reason: _Optional[_Union[ErrorReason, str]] = ...) -> None: ...

class Cancelled(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class JobResult(_message.Message):
    __slots__ = ("language", "segments", "diarize_records", "overlap", "centroids", "centroids_normalised", "speaker_gender", "provenance", "stage_timings", "waveform", "assigned_segments", "audio_duration_s")
    class SpeakerGenderEntry(_message.Message):
        __slots__ = ("key", "value")
        KEY_FIELD_NUMBER: _ClassVar[int]
        VALUE_FIELD_NUMBER: _ClassVar[int]
        key: str
        value: Gender
        def __init__(self, key: _Optional[str] = ..., value: _Optional[_Union[Gender, _Mapping]] = ...) -> None: ...
    class WaveformEntry(_message.Message):
        __slots__ = ("key", "value")
        KEY_FIELD_NUMBER: _ClassVar[int]
        VALUE_FIELD_NUMBER: _ClassVar[int]
        key: str
        value: WaveformResolution
        def __init__(self, key: _Optional[str] = ..., value: _Optional[_Union[WaveformResolution, _Mapping]] = ...) -> None: ...
    LANGUAGE_FIELD_NUMBER: _ClassVar[int]
    SEGMENTS_FIELD_NUMBER: _ClassVar[int]
    DIARIZE_RECORDS_FIELD_NUMBER: _ClassVar[int]
    OVERLAP_FIELD_NUMBER: _ClassVar[int]
    CENTROIDS_FIELD_NUMBER: _ClassVar[int]
    CENTROIDS_NORMALISED_FIELD_NUMBER: _ClassVar[int]
    SPEAKER_GENDER_FIELD_NUMBER: _ClassVar[int]
    PROVENANCE_FIELD_NUMBER: _ClassVar[int]
    STAGE_TIMINGS_FIELD_NUMBER: _ClassVar[int]
    WAVEFORM_FIELD_NUMBER: _ClassVar[int]
    ASSIGNED_SEGMENTS_FIELD_NUMBER: _ClassVar[int]
    AUDIO_DURATION_S_FIELD_NUMBER: _ClassVar[int]
    language: str
    segments: _containers.RepeatedCompositeFieldContainer[Segment]
    diarize_records: _containers.RepeatedCompositeFieldContainer[DiarizeRecord]
    overlap: Overlap
    centroids: _containers.RepeatedCompositeFieldContainer[Centroid]
    centroids_normalised: bool
    speaker_gender: _containers.MessageMap[str, Gender]
    provenance: Provenance
    stage_timings: StageTimings
    waveform: _containers.MessageMap[str, WaveformResolution]
    assigned_segments: _containers.RepeatedCompositeFieldContainer[AssignedSegment]
    audio_duration_s: float
    def __init__(self, language: _Optional[str] = ..., segments: _Optional[_Iterable[_Union[Segment, _Mapping]]] = ..., diarize_records: _Optional[_Iterable[_Union[DiarizeRecord, _Mapping]]] = ..., overlap: _Optional[_Union[Overlap, _Mapping]] = ..., centroids: _Optional[_Iterable[_Union[Centroid, _Mapping]]] = ..., centroids_normalised: _Optional[bool] = ..., speaker_gender: _Optional[_Mapping[str, Gender]] = ..., provenance: _Optional[_Union[Provenance, _Mapping]] = ..., stage_timings: _Optional[_Union[StageTimings, _Mapping]] = ..., waveform: _Optional[_Mapping[str, WaveformResolution]] = ..., assigned_segments: _Optional[_Iterable[_Union[AssignedSegment, _Mapping]]] = ..., audio_duration_s: _Optional[float] = ...) -> None: ...

class Word(_message.Message):
    __slots__ = ("word", "start_s", "end_s", "probability")
    WORD_FIELD_NUMBER: _ClassVar[int]
    START_S_FIELD_NUMBER: _ClassVar[int]
    END_S_FIELD_NUMBER: _ClassVar[int]
    PROBABILITY_FIELD_NUMBER: _ClassVar[int]
    word: str
    start_s: float
    end_s: float
    probability: float
    def __init__(self, word: _Optional[str] = ..., start_s: _Optional[float] = ..., end_s: _Optional[float] = ..., probability: _Optional[float] = ...) -> None: ...

class Segment(_message.Message):
    __slots__ = ("text", "start_s", "end_s", "words")
    TEXT_FIELD_NUMBER: _ClassVar[int]
    START_S_FIELD_NUMBER: _ClassVar[int]
    END_S_FIELD_NUMBER: _ClassVar[int]
    WORDS_FIELD_NUMBER: _ClassVar[int]
    text: str
    start_s: float
    end_s: float
    words: _containers.RepeatedCompositeFieldContainer[Word]
    def __init__(self, text: _Optional[str] = ..., start_s: _Optional[float] = ..., end_s: _Optional[float] = ..., words: _Optional[_Iterable[_Union[Word, _Mapping]]] = ...) -> None: ...

class DiarizeRecord(_message.Message):
    __slots__ = ("start_s", "end_s", "speaker")
    START_S_FIELD_NUMBER: _ClassVar[int]
    END_S_FIELD_NUMBER: _ClassVar[int]
    SPEAKER_FIELD_NUMBER: _ClassVar[int]
    start_s: float
    end_s: float
    speaker: str
    def __init__(self, start_s: _Optional[float] = ..., end_s: _Optional[float] = ..., speaker: _Optional[str] = ...) -> None: ...

class Overlap(_message.Message):
    __slots__ = ("count", "duration_s", "regions")
    COUNT_FIELD_NUMBER: _ClassVar[int]
    DURATION_S_FIELD_NUMBER: _ClassVar[int]
    REGIONS_FIELD_NUMBER: _ClassVar[int]
    count: int
    duration_s: float
    regions: _containers.RepeatedCompositeFieldContainer[TimeSpan]
    def __init__(self, count: _Optional[int] = ..., duration_s: _Optional[float] = ..., regions: _Optional[_Iterable[_Union[TimeSpan, _Mapping]]] = ...) -> None: ...

class Centroid(_message.Message):
    __slots__ = ("label", "vector", "chunk_count", "speech_seconds")
    LABEL_FIELD_NUMBER: _ClassVar[int]
    VECTOR_FIELD_NUMBER: _ClassVar[int]
    CHUNK_COUNT_FIELD_NUMBER: _ClassVar[int]
    SPEECH_SECONDS_FIELD_NUMBER: _ClassVar[int]
    label: str
    vector: _containers.RepeatedScalarFieldContainer[float]
    chunk_count: int
    speech_seconds: float
    def __init__(self, label: _Optional[str] = ..., vector: _Optional[_Iterable[float]] = ..., chunk_count: _Optional[int] = ..., speech_seconds: _Optional[float] = ...) -> None: ...

class Gender(_message.Message):
    __slots__ = ("label", "confidence", "windows")
    LABEL_FIELD_NUMBER: _ClassVar[int]
    CONFIDENCE_FIELD_NUMBER: _ClassVar[int]
    WINDOWS_FIELD_NUMBER: _ClassVar[int]
    label: str
    confidence: float
    windows: int
    def __init__(self, label: _Optional[str] = ..., confidence: _Optional[float] = ..., windows: _Optional[int] = ...) -> None: ...

class Provenance(_message.Message):
    __slots__ = ("diarization_provider", "diarization_model", "asr_provider", "asr_model", "asr_routing_reason", "engine_version", "kernel_tier", "segmentation_math", "embedding_math", "embed_window_rule")
    DIARIZATION_PROVIDER_FIELD_NUMBER: _ClassVar[int]
    DIARIZATION_MODEL_FIELD_NUMBER: _ClassVar[int]
    ASR_PROVIDER_FIELD_NUMBER: _ClassVar[int]
    ASR_MODEL_FIELD_NUMBER: _ClassVar[int]
    ASR_ROUTING_REASON_FIELD_NUMBER: _ClassVar[int]
    ENGINE_VERSION_FIELD_NUMBER: _ClassVar[int]
    KERNEL_TIER_FIELD_NUMBER: _ClassVar[int]
    SEGMENTATION_MATH_FIELD_NUMBER: _ClassVar[int]
    EMBEDDING_MATH_FIELD_NUMBER: _ClassVar[int]
    EMBED_WINDOW_RULE_FIELD_NUMBER: _ClassVar[int]
    diarization_provider: str
    diarization_model: str
    asr_provider: str
    asr_model: str
    asr_routing_reason: str
    engine_version: str
    kernel_tier: str
    segmentation_math: str
    embedding_math: str
    embed_window_rule: str
    def __init__(self, diarization_provider: _Optional[str] = ..., diarization_model: _Optional[str] = ..., asr_provider: _Optional[str] = ..., asr_model: _Optional[str] = ..., asr_routing_reason: _Optional[str] = ..., engine_version: _Optional[str] = ..., kernel_tier: _Optional[str] = ..., segmentation_math: _Optional[str] = ..., embedding_math: _Optional[str] = ..., embed_window_rule: _Optional[str] = ...) -> None: ...

class StageTimings(_message.Message):
    __slots__ = ("seconds", "transfer", "decode")
    class SecondsEntry(_message.Message):
        __slots__ = ("key", "value")
        KEY_FIELD_NUMBER: _ClassVar[int]
        VALUE_FIELD_NUMBER: _ClassVar[int]
        key: str
        value: float
        def __init__(self, key: _Optional[str] = ..., value: _Optional[float] = ...) -> None: ...
    SECONDS_FIELD_NUMBER: _ClassVar[int]
    TRANSFER_FIELD_NUMBER: _ClassVar[int]
    DECODE_FIELD_NUMBER: _ClassVar[int]
    seconds: _containers.ScalarMap[str, float]
    transfer: Transfer
    decode: Decode
    def __init__(self, seconds: _Optional[_Mapping[str, float]] = ..., transfer: _Optional[_Union[Transfer, _Mapping]] = ..., decode: _Optional[_Union[Decode, _Mapping]] = ...) -> None: ...

class Transfer(_message.Message):
    __slots__ = ("h2d_bytes", "d2h_bytes", "pcie_copies", "upstream_h2d_bytes")
    H2D_BYTES_FIELD_NUMBER: _ClassVar[int]
    D2H_BYTES_FIELD_NUMBER: _ClassVar[int]
    PCIE_COPIES_FIELD_NUMBER: _ClassVar[int]
    UPSTREAM_H2D_BYTES_FIELD_NUMBER: _ClassVar[int]
    h2d_bytes: int
    d2h_bytes: int
    pcie_copies: int
    upstream_h2d_bytes: int
    def __init__(self, h2d_bytes: _Optional[int] = ..., d2h_bytes: _Optional[int] = ..., pcie_copies: _Optional[int] = ..., upstream_h2d_bytes: _Optional[int] = ...) -> None: ...

class Decode(_message.Message):
    __slots__ = ("first_audio_s", "bytes_read", "object_bytes")
    FIRST_AUDIO_S_FIELD_NUMBER: _ClassVar[int]
    BYTES_READ_FIELD_NUMBER: _ClassVar[int]
    OBJECT_BYTES_FIELD_NUMBER: _ClassVar[int]
    first_audio_s: float
    bytes_read: int
    object_bytes: int
    def __init__(self, first_audio_s: _Optional[float] = ..., bytes_read: _Optional[int] = ..., object_bytes: _Optional[int] = ...) -> None: ...

class WaveformResolution(_message.Message):
    __slots__ = ("data", "samples", "duration", "sample_rate")
    DATA_FIELD_NUMBER: _ClassVar[int]
    SAMPLES_FIELD_NUMBER: _ClassVar[int]
    DURATION_FIELD_NUMBER: _ClassVar[int]
    SAMPLE_RATE_FIELD_NUMBER: _ClassVar[int]
    data: _containers.RepeatedScalarFieldContainer[int]
    samples: int
    duration: float
    sample_rate: int
    def __init__(self, data: _Optional[_Iterable[int]] = ..., samples: _Optional[int] = ..., duration: _Optional[float] = ..., sample_rate: _Optional[int] = ...) -> None: ...

class AssignedWord(_message.Message):
    __slots__ = ("word", "start_s", "end_s", "probability", "speaker")
    WORD_FIELD_NUMBER: _ClassVar[int]
    START_S_FIELD_NUMBER: _ClassVar[int]
    END_S_FIELD_NUMBER: _ClassVar[int]
    PROBABILITY_FIELD_NUMBER: _ClassVar[int]
    SPEAKER_FIELD_NUMBER: _ClassVar[int]
    word: str
    start_s: float
    end_s: float
    probability: float
    speaker: str
    def __init__(self, word: _Optional[str] = ..., start_s: _Optional[float] = ..., end_s: _Optional[float] = ..., probability: _Optional[float] = ..., speaker: _Optional[str] = ...) -> None: ...

class AssignedSegment(_message.Message):
    __slots__ = ("text", "start_s", "end_s", "speaker", "words")
    TEXT_FIELD_NUMBER: _ClassVar[int]
    START_S_FIELD_NUMBER: _ClassVar[int]
    END_S_FIELD_NUMBER: _ClassVar[int]
    SPEAKER_FIELD_NUMBER: _ClassVar[int]
    WORDS_FIELD_NUMBER: _ClassVar[int]
    text: str
    start_s: float
    end_s: float
    speaker: str
    words: _containers.RepeatedCompositeFieldContainer[AssignedWord]
    def __init__(self, text: _Optional[str] = ..., start_s: _Optional[float] = ..., end_s: _Optional[float] = ..., speaker: _Optional[str] = ..., words: _Optional[_Iterable[_Union[AssignedWord, _Mapping]]] = ...) -> None: ...

class CancelRequest(_message.Message):
    __slots__ = ("job_id",)
    JOB_ID_FIELD_NUMBER: _ClassVar[int]
    job_id: str
    def __init__(self, job_id: _Optional[str] = ...) -> None: ...

class CancelResponse(_message.Message):
    __slots__ = ("found",)
    FOUND_FIELD_NUMBER: _ClassVar[int]
    found: bool
    def __init__(self, found: _Optional[bool] = ...) -> None: ...

class GetRequest(_message.Message):
    __slots__ = ("job_id",)
    JOB_ID_FIELD_NUMBER: _ClassVar[int]
    job_id: str
    def __init__(self, job_id: _Optional[str] = ...) -> None: ...

class ForgetRequest(_message.Message):
    __slots__ = ("file_ref",)
    FILE_REF_FIELD_NUMBER: _ClassVar[int]
    file_ref: str
    def __init__(self, file_ref: _Optional[str] = ...) -> None: ...

class ForgetResponse(_message.Message):
    __slots__ = ("results_dropped", "journal_entries_dropped", "spool_files_removed")
    RESULTS_DROPPED_FIELD_NUMBER: _ClassVar[int]
    JOURNAL_ENTRIES_DROPPED_FIELD_NUMBER: _ClassVar[int]
    SPOOL_FILES_REMOVED_FIELD_NUMBER: _ClassVar[int]
    results_dropped: int
    journal_entries_dropped: int
    spool_files_removed: int
    def __init__(self, results_dropped: _Optional[int] = ..., journal_entries_dropped: _Optional[int] = ..., spool_files_removed: _Optional[int] = ...) -> None: ...

class EmbedRequest(_message.Message):
    __slots__ = ("source", "samples_f32le", "audio_stream_index", "items", "priority", "fairness_key", "required_features", "request_gender")
    SOURCE_FIELD_NUMBER: _ClassVar[int]
    SAMPLES_F32LE_FIELD_NUMBER: _ClassVar[int]
    AUDIO_STREAM_INDEX_FIELD_NUMBER: _ClassVar[int]
    ITEMS_FIELD_NUMBER: _ClassVar[int]
    PRIORITY_FIELD_NUMBER: _ClassVar[int]
    FAIRNESS_KEY_FIELD_NUMBER: _ClassVar[int]
    REQUIRED_FEATURES_FIELD_NUMBER: _ClassVar[int]
    REQUEST_GENDER_FIELD_NUMBER: _ClassVar[int]
    source: Source
    samples_f32le: bytes
    audio_stream_index: int
    items: _containers.RepeatedCompositeFieldContainer[EmbedItem]
    priority: Priority
    fairness_key: bytes
    required_features: _containers.RepeatedScalarFieldContainer[str]
    request_gender: bool
    def __init__(self, source: _Optional[_Union[Source, _Mapping]] = ..., samples_f32le: _Optional[bytes] = ..., audio_stream_index: _Optional[int] = ..., items: _Optional[_Iterable[_Union[EmbedItem, _Mapping]]] = ..., priority: _Optional[_Union[Priority, str]] = ..., fairness_key: _Optional[bytes] = ..., required_features: _Optional[_Iterable[str]] = ..., request_gender: _Optional[bool] = ...) -> None: ...

class EmbedItem(_message.Message):
    __slots__ = ("item_id", "windows")
    ITEM_ID_FIELD_NUMBER: _ClassVar[int]
    WINDOWS_FIELD_NUMBER: _ClassVar[int]
    item_id: str
    windows: _containers.RepeatedCompositeFieldContainer[TimeSpan]
    def __init__(self, item_id: _Optional[str] = ..., windows: _Optional[_Iterable[_Union[TimeSpan, _Mapping]]] = ...) -> None: ...

class EmbedResponse(_message.Message):
    __slots__ = ("vectors", "provenance")
    VECTORS_FIELD_NUMBER: _ClassVar[int]
    PROVENANCE_FIELD_NUMBER: _ClassVar[int]
    vectors: _containers.RepeatedCompositeFieldContainer[EmbedVector]
    provenance: Provenance
    def __init__(self, vectors: _Optional[_Iterable[_Union[EmbedVector, _Mapping]]] = ..., provenance: _Optional[_Union[Provenance, _Mapping]] = ...) -> None: ...

class EmbedVector(_message.Message):
    __slots__ = ("item_id", "vector", "quality", "windows_used", "skipped", "gender")
    ITEM_ID_FIELD_NUMBER: _ClassVar[int]
    VECTOR_FIELD_NUMBER: _ClassVar[int]
    QUALITY_FIELD_NUMBER: _ClassVar[int]
    WINDOWS_USED_FIELD_NUMBER: _ClassVar[int]
    SKIPPED_FIELD_NUMBER: _ClassVar[int]
    GENDER_FIELD_NUMBER: _ClassVar[int]
    item_id: str
    vector: _containers.RepeatedScalarFieldContainer[float]
    quality: float
    windows_used: int
    skipped: SkipReason
    gender: Gender
    def __init__(self, item_id: _Optional[str] = ..., vector: _Optional[_Iterable[float]] = ..., quality: _Optional[float] = ..., windows_used: _Optional[int] = ..., skipped: _Optional[_Union[SkipReason, str]] = ..., gender: _Optional[_Union[Gender, _Mapping]] = ...) -> None: ...

class ClusterRequest(_message.Message):
    __slots__ = ("options", "ids", "vectors_f32le")
    OPTIONS_FIELD_NUMBER: _ClassVar[int]
    IDS_FIELD_NUMBER: _ClassVar[int]
    VECTORS_F32LE_FIELD_NUMBER: _ClassVar[int]
    options: ClusterOptions
    ids: _containers.RepeatedScalarFieldContainer[bytes]
    vectors_f32le: bytes
    def __init__(self, options: _Optional[_Union[ClusterOptions, _Mapping]] = ..., ids: _Optional[_Iterable[bytes]] = ..., vectors_f32le: _Optional[bytes] = ...) -> None: ...

class ClusterOptions(_message.Message):
    __slots__ = ("dim", "min_raw_cosine", "priority", "required_features")
    DIM_FIELD_NUMBER: _ClassVar[int]
    MIN_RAW_COSINE_FIELD_NUMBER: _ClassVar[int]
    PRIORITY_FIELD_NUMBER: _ClassVar[int]
    REQUIRED_FEATURES_FIELD_NUMBER: _ClassVar[int]
    dim: int
    min_raw_cosine: float
    priority: Priority
    required_features: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, dim: _Optional[int] = ..., min_raw_cosine: _Optional[float] = ..., priority: _Optional[_Union[Priority, str]] = ..., required_features: _Optional[_Iterable[str]] = ...) -> None: ...

class ClusterResponse(_message.Message):
    __slots__ = ("labels", "clusters", "diagnostics", "invalid_rows")
    LABELS_FIELD_NUMBER: _ClassVar[int]
    CLUSTERS_FIELD_NUMBER: _ClassVar[int]
    DIAGNOSTICS_FIELD_NUMBER: _ClassVar[int]
    INVALID_ROWS_FIELD_NUMBER: _ClassVar[int]
    labels: _containers.RepeatedScalarFieldContainer[int]
    clusters: _containers.RepeatedCompositeFieldContainer[ClusterGeometry]
    diagnostics: ClusterDiagnostics
    invalid_rows: _containers.RepeatedScalarFieldContainer[int]
    def __init__(self, labels: _Optional[_Iterable[int]] = ..., clusters: _Optional[_Iterable[_Union[ClusterGeometry, _Mapping]]] = ..., diagnostics: _Optional[_Union[ClusterDiagnostics, _Mapping]] = ..., invalid_rows: _Optional[_Iterable[int]] = ...) -> None: ...

class ClusterGeometry(_message.Message):
    __slots__ = ("label", "size", "min_cosine", "mean_cosine_to_centroid")
    LABEL_FIELD_NUMBER: _ClassVar[int]
    SIZE_FIELD_NUMBER: _ClassVar[int]
    MIN_COSINE_FIELD_NUMBER: _ClassVar[int]
    MEAN_COSINE_TO_CENTROID_FIELD_NUMBER: _ClassVar[int]
    label: int
    size: int
    min_cosine: float
    mean_cosine_to_centroid: float
    def __init__(self, label: _Optional[int] = ..., size: _Optional[int] = ..., min_cosine: _Optional[float] = ..., mean_cosine_to_centroid: _Optional[float] = ...) -> None: ...

class ClusterDiagnostics(_message.Message):
    __slots__ = ("vectors", "components", "largest_component", "band_pairs", "backend", "seconds")
    VECTORS_FIELD_NUMBER: _ClassVar[int]
    COMPONENTS_FIELD_NUMBER: _ClassVar[int]
    LARGEST_COMPONENT_FIELD_NUMBER: _ClassVar[int]
    BAND_PAIRS_FIELD_NUMBER: _ClassVar[int]
    BACKEND_FIELD_NUMBER: _ClassVar[int]
    SECONDS_FIELD_NUMBER: _ClassVar[int]
    vectors: int
    components: int
    largest_component: int
    band_pairs: int
    backend: str
    seconds: float
    def __init__(self, vectors: _Optional[int] = ..., components: _Optional[int] = ..., largest_component: _Optional[int] = ..., band_pairs: _Optional[int] = ..., backend: _Optional[str] = ..., seconds: _Optional[float] = ...) -> None: ...

class RedactRequest(_message.Message):
    __slots__ = ("job_id", "file_ref", "source", "audio_stream_index", "intervals", "style", "fade_ms", "container_hint", "output", "priority", "fairness_key", "deadline_s", "required_features")
    JOB_ID_FIELD_NUMBER: _ClassVar[int]
    FILE_REF_FIELD_NUMBER: _ClassVar[int]
    SOURCE_FIELD_NUMBER: _ClassVar[int]
    AUDIO_STREAM_INDEX_FIELD_NUMBER: _ClassVar[int]
    INTERVALS_FIELD_NUMBER: _ClassVar[int]
    STYLE_FIELD_NUMBER: _ClassVar[int]
    FADE_MS_FIELD_NUMBER: _ClassVar[int]
    CONTAINER_HINT_FIELD_NUMBER: _ClassVar[int]
    OUTPUT_FIELD_NUMBER: _ClassVar[int]
    PRIORITY_FIELD_NUMBER: _ClassVar[int]
    FAIRNESS_KEY_FIELD_NUMBER: _ClassVar[int]
    DEADLINE_S_FIELD_NUMBER: _ClassVar[int]
    REQUIRED_FEATURES_FIELD_NUMBER: _ClassVar[int]
    job_id: str
    file_ref: str
    source: Source
    audio_stream_index: int
    intervals: _containers.RepeatedCompositeFieldContainer[TimeSpan]
    style: RedactStyle
    fade_ms: int
    container_hint: str
    output: S3Object
    priority: Priority
    fairness_key: bytes
    deadline_s: int
    required_features: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, job_id: _Optional[str] = ..., file_ref: _Optional[str] = ..., source: _Optional[_Union[Source, _Mapping]] = ..., audio_stream_index: _Optional[int] = ..., intervals: _Optional[_Iterable[_Union[TimeSpan, _Mapping]]] = ..., style: _Optional[_Union[RedactStyle, str]] = ..., fade_ms: _Optional[int] = ..., container_hint: _Optional[str] = ..., output: _Optional[_Union[S3Object, _Mapping]] = ..., priority: _Optional[_Union[Priority, str]] = ..., fairness_key: _Optional[bytes] = ..., deadline_s: _Optional[int] = ..., required_features: _Optional[_Iterable[str]] = ...) -> None: ...

class RedactResult(_message.Message):
    __slots__ = ("object_key", "bytes", "duration_s", "sha256")
    OBJECT_KEY_FIELD_NUMBER: _ClassVar[int]
    BYTES_FIELD_NUMBER: _ClassVar[int]
    DURATION_S_FIELD_NUMBER: _ClassVar[int]
    SHA256_FIELD_NUMBER: _ClassVar[int]
    object_key: str
    bytes: int
    duration_s: float
    sha256: str
    def __init__(self, object_key: _Optional[str] = ..., bytes: _Optional[int] = ..., duration_s: _Optional[float] = ..., sha256: _Optional[str] = ...) -> None: ...

class CapacityRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class ContractVersion(_message.Message):
    __slots__ = ("major", "minor")
    MAJOR_FIELD_NUMBER: _ClassVar[int]
    MINOR_FIELD_NUMBER: _ClassVar[int]
    major: int
    minor: int
    def __init__(self, major: _Optional[int] = ..., minor: _Optional[int] = ...) -> None: ...

class Gpu(_message.Message):
    __slots__ = ("name", "total_mb", "profile")
    NAME_FIELD_NUMBER: _ClassVar[int]
    TOTAL_MB_FIELD_NUMBER: _ClassVar[int]
    PROFILE_FIELD_NUMBER: _ClassVar[int]
    name: str
    total_mb: int
    profile: str
    def __init__(self, name: _Optional[str] = ..., total_mb: _Optional[int] = ..., profile: _Optional[str] = ...) -> None: ...

class CapacityResponse(_message.Message):
    __slots__ = ("contract_version", "features", "engine_id", "engine_version", "gpu", "config_sha256", "free_audio_seconds", "queue_depth", "loaded_models", "live_slots_free")
    class QueueDepthEntry(_message.Message):
        __slots__ = ("key", "value")
        KEY_FIELD_NUMBER: _ClassVar[int]
        VALUE_FIELD_NUMBER: _ClassVar[int]
        key: str
        value: int
        def __init__(self, key: _Optional[str] = ..., value: _Optional[int] = ...) -> None: ...
    CONTRACT_VERSION_FIELD_NUMBER: _ClassVar[int]
    FEATURES_FIELD_NUMBER: _ClassVar[int]
    ENGINE_ID_FIELD_NUMBER: _ClassVar[int]
    ENGINE_VERSION_FIELD_NUMBER: _ClassVar[int]
    GPU_FIELD_NUMBER: _ClassVar[int]
    CONFIG_SHA256_FIELD_NUMBER: _ClassVar[int]
    FREE_AUDIO_SECONDS_FIELD_NUMBER: _ClassVar[int]
    QUEUE_DEPTH_FIELD_NUMBER: _ClassVar[int]
    LOADED_MODELS_FIELD_NUMBER: _ClassVar[int]
    LIVE_SLOTS_FREE_FIELD_NUMBER: _ClassVar[int]
    contract_version: ContractVersion
    features: _containers.RepeatedScalarFieldContainer[str]
    engine_id: str
    engine_version: str
    gpu: Gpu
    config_sha256: str
    free_audio_seconds: float
    queue_depth: _containers.ScalarMap[str, int]
    loaded_models: _containers.RepeatedScalarFieldContainer[str]
    live_slots_free: int
    def __init__(self, contract_version: _Optional[_Union[ContractVersion, _Mapping]] = ..., features: _Optional[_Iterable[str]] = ..., engine_id: _Optional[str] = ..., engine_version: _Optional[str] = ..., gpu: _Optional[_Union[Gpu, _Mapping]] = ..., config_sha256: _Optional[str] = ..., free_audio_seconds: _Optional[float] = ..., queue_depth: _Optional[_Mapping[str, int]] = ..., loaded_models: _Optional[_Iterable[str]] = ..., live_slots_free: _Optional[int] = ...) -> None: ...

class ClassifyRequest(_message.Message):
    __slots__ = ("model_id", "texts", "priority", "fairness_key", "required_features")
    MODEL_ID_FIELD_NUMBER: _ClassVar[int]
    TEXTS_FIELD_NUMBER: _ClassVar[int]
    PRIORITY_FIELD_NUMBER: _ClassVar[int]
    FAIRNESS_KEY_FIELD_NUMBER: _ClassVar[int]
    REQUIRED_FEATURES_FIELD_NUMBER: _ClassVar[int]
    model_id: str
    texts: _containers.RepeatedScalarFieldContainer[str]
    priority: Priority
    fairness_key: bytes
    required_features: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, model_id: _Optional[str] = ..., texts: _Optional[_Iterable[str]] = ..., priority: _Optional[_Union[Priority, str]] = ..., fairness_key: _Optional[bytes] = ..., required_features: _Optional[_Iterable[str]] = ...) -> None: ...

class ClassifyResponse(_message.Message):
    __slots__ = ("model_revision", "items")
    MODEL_REVISION_FIELD_NUMBER: _ClassVar[int]
    ITEMS_FIELD_NUMBER: _ClassVar[int]
    model_revision: str
    items: _containers.RepeatedCompositeFieldContainer[LabelScores]
    def __init__(self, model_revision: _Optional[str] = ..., items: _Optional[_Iterable[_Union[LabelScores, _Mapping]]] = ...) -> None: ...

class LabelScores(_message.Message):
    __slots__ = ("scores",)
    class ScoresEntry(_message.Message):
        __slots__ = ("key", "value")
        KEY_FIELD_NUMBER: _ClassVar[int]
        VALUE_FIELD_NUMBER: _ClassVar[int]
        key: str
        value: float
        def __init__(self, key: _Optional[str] = ..., value: _Optional[float] = ...) -> None: ...
    SCORES_FIELD_NUMBER: _ClassVar[int]
    scores: _containers.ScalarMap[str, float]
    def __init__(self, scores: _Optional[_Mapping[str, float]] = ...) -> None: ...

class RerankRequest(_message.Message):
    __slots__ = ("model_id", "query", "passages", "priority", "fairness_key", "required_features")
    MODEL_ID_FIELD_NUMBER: _ClassVar[int]
    QUERY_FIELD_NUMBER: _ClassVar[int]
    PASSAGES_FIELD_NUMBER: _ClassVar[int]
    PRIORITY_FIELD_NUMBER: _ClassVar[int]
    FAIRNESS_KEY_FIELD_NUMBER: _ClassVar[int]
    REQUIRED_FEATURES_FIELD_NUMBER: _ClassVar[int]
    model_id: str
    query: str
    passages: _containers.RepeatedScalarFieldContainer[str]
    priority: Priority
    fairness_key: bytes
    required_features: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, model_id: _Optional[str] = ..., query: _Optional[str] = ..., passages: _Optional[_Iterable[str]] = ..., priority: _Optional[_Union[Priority, str]] = ..., fairness_key: _Optional[bytes] = ..., required_features: _Optional[_Iterable[str]] = ...) -> None: ...

class RerankResponse(_message.Message):
    __slots__ = ("model_revision", "logits")
    MODEL_REVISION_FIELD_NUMBER: _ClassVar[int]
    LOGITS_FIELD_NUMBER: _ClassVar[int]
    model_revision: str
    logits: _containers.RepeatedScalarFieldContainer[float]
    def __init__(self, model_revision: _Optional[str] = ..., logits: _Optional[_Iterable[float]] = ...) -> None: ...

class EmbedTextRequest(_message.Message):
    __slots__ = ("model_id", "texts", "priority", "fairness_key", "required_features")
    MODEL_ID_FIELD_NUMBER: _ClassVar[int]
    TEXTS_FIELD_NUMBER: _ClassVar[int]
    PRIORITY_FIELD_NUMBER: _ClassVar[int]
    FAIRNESS_KEY_FIELD_NUMBER: _ClassVar[int]
    REQUIRED_FEATURES_FIELD_NUMBER: _ClassVar[int]
    model_id: str
    texts: _containers.RepeatedScalarFieldContainer[str]
    priority: Priority
    fairness_key: bytes
    required_features: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, model_id: _Optional[str] = ..., texts: _Optional[_Iterable[str]] = ..., priority: _Optional[_Union[Priority, str]] = ..., fairness_key: _Optional[bytes] = ..., required_features: _Optional[_Iterable[str]] = ...) -> None: ...

class EmbedTextResponse(_message.Message):
    __slots__ = ("model_revision", "vectors", "prompt_tokens")
    MODEL_REVISION_FIELD_NUMBER: _ClassVar[int]
    VECTORS_FIELD_NUMBER: _ClassVar[int]
    PROMPT_TOKENS_FIELD_NUMBER: _ClassVar[int]
    model_revision: str
    vectors: _containers.RepeatedCompositeFieldContainer[TextVector]
    prompt_tokens: int
    def __init__(self, model_revision: _Optional[str] = ..., vectors: _Optional[_Iterable[_Union[TextVector, _Mapping]]] = ..., prompt_tokens: _Optional[int] = ...) -> None: ...

class TextVector(_message.Message):
    __slots__ = ("values",)
    VALUES_FIELD_NUMBER: _ClassVar[int]
    values: _containers.RepeatedScalarFieldContainer[float]
    def __init__(self, values: _Optional[_Iterable[float]] = ...) -> None: ...

class NerRequest(_message.Message):
    __slots__ = ("model_id", "texts", "labels", "threshold", "flat_ner", "multi_label", "priority", "fairness_key", "required_features")
    MODEL_ID_FIELD_NUMBER: _ClassVar[int]
    TEXTS_FIELD_NUMBER: _ClassVar[int]
    LABELS_FIELD_NUMBER: _ClassVar[int]
    THRESHOLD_FIELD_NUMBER: _ClassVar[int]
    FLAT_NER_FIELD_NUMBER: _ClassVar[int]
    MULTI_LABEL_FIELD_NUMBER: _ClassVar[int]
    PRIORITY_FIELD_NUMBER: _ClassVar[int]
    FAIRNESS_KEY_FIELD_NUMBER: _ClassVar[int]
    REQUIRED_FEATURES_FIELD_NUMBER: _ClassVar[int]
    model_id: str
    texts: _containers.RepeatedScalarFieldContainer[str]
    labels: _containers.RepeatedScalarFieldContainer[str]
    threshold: float
    flat_ner: bool
    multi_label: bool
    priority: Priority
    fairness_key: bytes
    required_features: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, model_id: _Optional[str] = ..., texts: _Optional[_Iterable[str]] = ..., labels: _Optional[_Iterable[str]] = ..., threshold: _Optional[float] = ..., flat_ner: _Optional[bool] = ..., multi_label: _Optional[bool] = ..., priority: _Optional[_Union[Priority, str]] = ..., fairness_key: _Optional[bytes] = ..., required_features: _Optional[_Iterable[str]] = ...) -> None: ...

class NerResponse(_message.Message):
    __slots__ = ("model_revision", "items")
    MODEL_REVISION_FIELD_NUMBER: _ClassVar[int]
    ITEMS_FIELD_NUMBER: _ClassVar[int]
    model_revision: str
    items: _containers.RepeatedCompositeFieldContainer[TextSpans]
    def __init__(self, model_revision: _Optional[str] = ..., items: _Optional[_Iterable[_Union[TextSpans, _Mapping]]] = ...) -> None: ...

class DetectPiiRequest(_message.Message):
    __slots__ = ("texts", "language", "use_ner", "ner_model_id", "priority", "fairness_key", "required_features")
    TEXTS_FIELD_NUMBER: _ClassVar[int]
    LANGUAGE_FIELD_NUMBER: _ClassVar[int]
    USE_NER_FIELD_NUMBER: _ClassVar[int]
    NER_MODEL_ID_FIELD_NUMBER: _ClassVar[int]
    PRIORITY_FIELD_NUMBER: _ClassVar[int]
    FAIRNESS_KEY_FIELD_NUMBER: _ClassVar[int]
    REQUIRED_FEATURES_FIELD_NUMBER: _ClassVar[int]
    texts: _containers.RepeatedScalarFieldContainer[str]
    language: str
    use_ner: bool
    ner_model_id: str
    priority: Priority
    fairness_key: bytes
    required_features: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, texts: _Optional[_Iterable[str]] = ..., language: _Optional[str] = ..., use_ner: _Optional[bool] = ..., ner_model_id: _Optional[str] = ..., priority: _Optional[_Union[Priority, str]] = ..., fairness_key: _Optional[bytes] = ..., required_features: _Optional[_Iterable[str]] = ...) -> None: ...

class DetectPiiResponse(_message.Message):
    __slots__ = ("pii_revision", "items")
    PII_REVISION_FIELD_NUMBER: _ClassVar[int]
    ITEMS_FIELD_NUMBER: _ClassVar[int]
    pii_revision: str
    items: _containers.RepeatedCompositeFieldContainer[TextSpans]
    def __init__(self, pii_revision: _Optional[str] = ..., items: _Optional[_Iterable[_Union[TextSpans, _Mapping]]] = ...) -> None: ...

class TextSpans(_message.Message):
    __slots__ = ("spans",)
    SPANS_FIELD_NUMBER: _ClassVar[int]
    spans: _containers.RepeatedCompositeFieldContainer[TextSpan]
    def __init__(self, spans: _Optional[_Iterable[_Union[TextSpan, _Mapping]]] = ...) -> None: ...

class TextSpan(_message.Message):
    __slots__ = ("start", "end", "entity", "score", "recognizer")
    START_FIELD_NUMBER: _ClassVar[int]
    END_FIELD_NUMBER: _ClassVar[int]
    ENTITY_FIELD_NUMBER: _ClassVar[int]
    SCORE_FIELD_NUMBER: _ClassVar[int]
    RECOGNIZER_FIELD_NUMBER: _ClassVar[int]
    start: int
    end: int
    entity: str
    score: float
    recognizer: str
    def __init__(self, start: _Optional[int] = ..., end: _Optional[int] = ..., entity: _Optional[str] = ..., score: _Optional[float] = ..., recognizer: _Optional[str] = ...) -> None: ...

class SentencesRequest(_message.Message):
    __slots__ = ("texts", "language", "priority", "fairness_key", "required_features")
    TEXTS_FIELD_NUMBER: _ClassVar[int]
    LANGUAGE_FIELD_NUMBER: _ClassVar[int]
    PRIORITY_FIELD_NUMBER: _ClassVar[int]
    FAIRNESS_KEY_FIELD_NUMBER: _ClassVar[int]
    REQUIRED_FEATURES_FIELD_NUMBER: _ClassVar[int]
    texts: _containers.RepeatedScalarFieldContainer[str]
    language: str
    priority: Priority
    fairness_key: bytes
    required_features: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, texts: _Optional[_Iterable[str]] = ..., language: _Optional[str] = ..., priority: _Optional[_Union[Priority, str]] = ..., fairness_key: _Optional[bytes] = ..., required_features: _Optional[_Iterable[str]] = ...) -> None: ...

class SentencesResponse(_message.Message):
    __slots__ = ("splitter_revision", "items")
    SPLITTER_REVISION_FIELD_NUMBER: _ClassVar[int]
    ITEMS_FIELD_NUMBER: _ClassVar[int]
    splitter_revision: str
    items: _containers.RepeatedCompositeFieldContainer[TextSentences]
    def __init__(self, splitter_revision: _Optional[str] = ..., items: _Optional[_Iterable[_Union[TextSentences, _Mapping]]] = ...) -> None: ...

class TextSentences(_message.Message):
    __slots__ = ("sentences",)
    SENTENCES_FIELD_NUMBER: _ClassVar[int]
    sentences: _containers.RepeatedCompositeFieldContainer[CodePointRange]
    def __init__(self, sentences: _Optional[_Iterable[_Union[CodePointRange, _Mapping]]] = ...) -> None: ...

class CodePointRange(_message.Message):
    __slots__ = ("start", "end")
    START_FIELD_NUMBER: _ClassVar[int]
    END_FIELD_NUMBER: _ClassVar[int]
    start: int
    end: int
    def __init__(self, start: _Optional[int] = ..., end: _Optional[int] = ...) -> None: ...

class HeartbeatRequest(_message.Message):
    __slots__ = ("session_token", "duration_s")
    SESSION_TOKEN_FIELD_NUMBER: _ClassVar[int]
    DURATION_S_FIELD_NUMBER: _ClassVar[int]
    session_token: str
    duration_s: float
    def __init__(self, session_token: _Optional[str] = ..., duration_s: _Optional[float] = ...) -> None: ...

class HeartbeatResponse(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class GetProfileCentroidsRequest(_message.Message):
    __slots__ = ("session_token", "profile_uuids")
    SESSION_TOKEN_FIELD_NUMBER: _ClassVar[int]
    PROFILE_UUIDS_FIELD_NUMBER: _ClassVar[int]
    session_token: str
    profile_uuids: _containers.RepeatedScalarFieldContainer[bytes]
    def __init__(self, session_token: _Optional[str] = ..., profile_uuids: _Optional[_Iterable[bytes]] = ...) -> None: ...

class GetProfileCentroidsResponse(_message.Message):
    __slots__ = ("scope_key", "scope_version", "embedding_model", "model_revision", "math", "bands", "rows", "not_visible", "last")
    SCOPE_KEY_FIELD_NUMBER: _ClassVar[int]
    SCOPE_VERSION_FIELD_NUMBER: _ClassVar[int]
    EMBEDDING_MODEL_FIELD_NUMBER: _ClassVar[int]
    MODEL_REVISION_FIELD_NUMBER: _ClassVar[int]
    MATH_FIELD_NUMBER: _ClassVar[int]
    BANDS_FIELD_NUMBER: _ClassVar[int]
    ROWS_FIELD_NUMBER: _ClassVar[int]
    NOT_VISIBLE_FIELD_NUMBER: _ClassVar[int]
    LAST_FIELD_NUMBER: _ClassVar[int]
    scope_key: str
    scope_version: bytes
    embedding_model: str
    model_revision: str
    math: str
    bands: LiveBands
    rows: _containers.RepeatedCompositeFieldContainer[ProfileRow]
    not_visible: _containers.RepeatedScalarFieldContainer[bytes]
    last: bool
    def __init__(self, scope_key: _Optional[str] = ..., scope_version: _Optional[bytes] = ..., embedding_model: _Optional[str] = ..., model_revision: _Optional[str] = ..., math: _Optional[str] = ..., bands: _Optional[_Union[LiveBands, _Mapping]] = ..., rows: _Optional[_Iterable[_Union[ProfileRow, _Mapping]]] = ..., not_visible: _Optional[_Iterable[bytes]] = ..., last: _Optional[bool] = ...) -> None: ...

class ProfileRow(_message.Message):
    __slots__ = ("profile_uuid", "version", "vector_f32le")
    PROFILE_UUID_FIELD_NUMBER: _ClassVar[int]
    VERSION_FIELD_NUMBER: _ClassVar[int]
    VECTOR_F32LE_FIELD_NUMBER: _ClassVar[int]
    profile_uuid: bytes
    version: int
    vector_f32le: bytes
    def __init__(self, profile_uuid: _Optional[bytes] = ..., version: _Optional[int] = ..., vector_f32le: _Optional[bytes] = ...) -> None: ...

class LiveBands(_message.Message):
    __slots__ = ("high", "medium", "margin", "hysteresis", "hold_ticks", "min_evidence_s")
    HIGH_FIELD_NUMBER: _ClassVar[int]
    MEDIUM_FIELD_NUMBER: _ClassVar[int]
    MARGIN_FIELD_NUMBER: _ClassVar[int]
    HYSTERESIS_FIELD_NUMBER: _ClassVar[int]
    HOLD_TICKS_FIELD_NUMBER: _ClassVar[int]
    MIN_EVIDENCE_S_FIELD_NUMBER: _ClassVar[int]
    high: float
    medium: float
    margin: float
    hysteresis: float
    hold_ticks: int
    min_evidence_s: float
    def __init__(self, high: _Optional[float] = ..., medium: _Optional[float] = ..., margin: _Optional[float] = ..., hysteresis: _Optional[float] = ..., hold_ticks: _Optional[int] = ..., min_evidence_s: _Optional[float] = ...) -> None: ...

class ValidateIndexVersionRequest(_message.Message):
    __slots__ = ("session_token", "scope_version")
    SESSION_TOKEN_FIELD_NUMBER: _ClassVar[int]
    SCOPE_VERSION_FIELD_NUMBER: _ClassVar[int]
    session_token: str
    scope_version: bytes
    def __init__(self, session_token: _Optional[str] = ..., scope_version: _Optional[bytes] = ...) -> None: ...

class ValidateIndexVersionResponse(_message.Message):
    __slots__ = ("current", "voiceprints_allowed")
    CURRENT_FIELD_NUMBER: _ClassVar[int]
    VOICEPRINTS_ALLOWED_FIELD_NUMBER: _ClassVar[int]
    current: bool
    voiceprints_allowed: bool
    def __init__(self, current: _Optional[bool] = ..., voiceprints_allowed: _Optional[bool] = ...) -> None: ...

class CheckpointRequest(_message.Message):
    __slots__ = ("session_token", "seq", "duration_s", "live_segments", "archive")
    SESSION_TOKEN_FIELD_NUMBER: _ClassVar[int]
    SEQ_FIELD_NUMBER: _ClassVar[int]
    DURATION_S_FIELD_NUMBER: _ClassVar[int]
    LIVE_SEGMENTS_FIELD_NUMBER: _ClassVar[int]
    ARCHIVE_FIELD_NUMBER: _ClassVar[int]
    session_token: str
    seq: int
    duration_s: float
    live_segments: _containers.RepeatedCompositeFieldContainer[LiveSegment]
    archive: LiveArchive
    def __init__(self, session_token: _Optional[str] = ..., seq: _Optional[int] = ..., duration_s: _Optional[float] = ..., live_segments: _Optional[_Iterable[_Union[LiveSegment, _Mapping]]] = ..., archive: _Optional[_Union[LiveArchive, _Mapping]] = ...) -> None: ...

class CheckpointResponse(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class LiveSegment(_message.Message):
    __slots__ = ("segment", "speaker")
    SEGMENT_FIELD_NUMBER: _ClassVar[int]
    SPEAKER_FIELD_NUMBER: _ClassVar[int]
    segment: Segment
    speaker: int
    def __init__(self, segment: _Optional[_Union[Segment, _Mapping]] = ..., speaker: _Optional[int] = ...) -> None: ...

class LiveArchive(_message.Message):
    __slots__ = ("object_key", "upload_id", "parts")
    OBJECT_KEY_FIELD_NUMBER: _ClassVar[int]
    UPLOAD_ID_FIELD_NUMBER: _ClassVar[int]
    PARTS_FIELD_NUMBER: _ClassVar[int]
    object_key: str
    upload_id: str
    parts: _containers.RepeatedCompositeFieldContainer[ArchivePart]
    def __init__(self, object_key: _Optional[str] = ..., upload_id: _Optional[str] = ..., parts: _Optional[_Iterable[_Union[ArchivePart, _Mapping]]] = ...) -> None: ...

class ArchivePart(_message.Message):
    __slots__ = ("number", "etag", "bytes")
    NUMBER_FIELD_NUMBER: _ClassVar[int]
    ETAG_FIELD_NUMBER: _ClassVar[int]
    BYTES_FIELD_NUMBER: _ClassVar[int]
    number: int
    etag: str
    bytes: int
    def __init__(self, number: _Optional[int] = ..., etag: _Optional[str] = ..., bytes: _Optional[int] = ...) -> None: ...

class SessionEndedRequest(_message.Message):
    __slots__ = ("session_token", "reason", "duration_s", "object_key", "bytes", "sha256", "archive_complete", "tail_live_segments", "provenance", "pins")
    SESSION_TOKEN_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    DURATION_S_FIELD_NUMBER: _ClassVar[int]
    OBJECT_KEY_FIELD_NUMBER: _ClassVar[int]
    BYTES_FIELD_NUMBER: _ClassVar[int]
    SHA256_FIELD_NUMBER: _ClassVar[int]
    ARCHIVE_COMPLETE_FIELD_NUMBER: _ClassVar[int]
    TAIL_LIVE_SEGMENTS_FIELD_NUMBER: _ClassVar[int]
    PROVENANCE_FIELD_NUMBER: _ClassVar[int]
    PINS_FIELD_NUMBER: _ClassVar[int]
    session_token: str
    reason: str
    duration_s: float
    object_key: str
    bytes: int
    sha256: str
    archive_complete: bool
    tail_live_segments: _containers.RepeatedCompositeFieldContainer[LiveSegment]
    provenance: Provenance
    pins: _containers.RepeatedCompositeFieldContainer[LivePin]
    def __init__(self, session_token: _Optional[str] = ..., reason: _Optional[str] = ..., duration_s: _Optional[float] = ..., object_key: _Optional[str] = ..., bytes: _Optional[int] = ..., sha256: _Optional[str] = ..., archive_complete: _Optional[bool] = ..., tail_live_segments: _Optional[_Iterable[_Union[LiveSegment, _Mapping]]] = ..., provenance: _Optional[_Union[Provenance, _Mapping]] = ..., pins: _Optional[_Iterable[_Union[LivePin, _Mapping]]] = ...) -> None: ...

class SessionEndedResponse(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class LivePin(_message.Message):
    __slots__ = ("speaker", "profile_uuid")
    SPEAKER_FIELD_NUMBER: _ClassVar[int]
    PROFILE_UUID_FIELD_NUMBER: _ClassVar[int]
    speaker: int
    profile_uuid: bytes
    def __init__(self, speaker: _Optional[int] = ..., profile_uuid: _Optional[bytes] = ...) -> None: ...
