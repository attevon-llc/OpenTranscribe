//! The label values and label sets of the engine's metrics (closed enums, never free strings),
//! re-exported by [`crate::metrics`].
//!
//! Docs: prometheus-client 0.26.0 (`EncodeLabelSet`, `EncodeLabelValue`).

use prometheus_client::encoding::{EncodeLabelSet, EncodeLabelValue, LabelValueEncoder};

use crate::admission::RejectReason;
use crate::class::Class;
use crate::stage::StageName;
use crate::transfer::{Direction, HostMemory, TransferKind};

/// Implements `EncodeLabelValue` for a fieldless enum through its `as_str()`.
macro_rules! label_value {
    ($($t:ty),* $(,)?) => {$(
        impl EncodeLabelValue for $t {
            fn encode(&self, encoder: &mut LabelValueEncoder<'_>) -> Result<(), std::fmt::Error> {
                std::fmt::Write::write_str(encoder, self.as_str())
            }
        }
    )*};
}

/// Declares a fieldless label enum with `ALL` and `as_str()`.
macro_rules! label_enum {
    ($(#[$m:meta])* $name:ident { $($(#[$vm:meta])* $v:ident => $s:literal),* $(,)? }) => {
        $(#[$m])*
        #[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
        pub enum $name { $($(#[$vm])* $v),* }
        impl $name {
            /// Every value, in declaration order.
            pub const ALL: &'static [Self] = &[$(Self::$v),*];
            /// The label value.
            #[must_use]
            pub const fn as_str(self) -> &'static str {
                match self { $(Self::$v => $s),* }
            }
        }
        label_value!($name);
    };
}

label_enum!(
    /// How a job ended (`ot_engine_jobs_total{outcome}`).
    JobOutcome {
        /// A result was delivered.
        Succeeded => "succeeded",
        /// Cancelled by the client.
        Cancelled => "cancelled",
        /// Draining, fault or infrastructure failure.
        Unavailable => "unavailable",
        /// Bad request or undecodable media.
        InvalidArgument => "invalid_argument",
        /// Contract or model mismatch.
        FailedPrecondition => "failed_precondition",
        /// Deadline passed.
        DeadlineExceeded => "deadline_exceeded",
        /// A bug.
        Internal => "internal",
    }
);

label_enum!(
    /// What a job computed (`ot_engine_job_rtf{kind}`).
    JobKind {
        /// Diarization job.
        Diarize => "diarize",
        /// Embed request.
        Embed => "embed",
    }
);

label_enum!(
    /// Which way the live control loop moved the batch share
    /// (`ot_engine_sched_adjust_total{direction}`).
    SchedDirection {
        /// Live latency was over budget: the share halved.
        Shrink => "shrink",
        /// Live latency recovered: the share grew one step.
        Grow => "grow",
    }
);

label_enum!(
    /// A loaded model (`model` label). Lanes add a variant with the model they load.
    ModelLabel {
        /// speakrs with the pyannote community-1 weights (segmentation + WeSpeaker).
        SpeakrsCommunity1 => "speakrs-community1",
        /// Native Whisper large-v3-turbo (`ot-whisper`).
        WhisperLargeV3Turbo => "whisper-large-v3-turbo",
        /// Native Whisper large-v3 (multilingual, translates).
        WhisperLargeV3 => "whisper-large-v3",
        /// Native Whisper large-v2.
        WhisperLargeV2 => "whisper-large-v2",
        /// Native Whisper large-v1 (`openai/whisper-large`).
        WhisperLargeV1 => "whisper-large-v1",
        /// Native Whisper medium, multilingual.
        WhisperMedium => "whisper-medium",
        /// Native Whisper medium.en.
        WhisperMediumEn => "whisper-medium.en",
        /// Native Whisper tiny, multilingual: the engine's Whisper slot under a `light-tiny` class.
        WhisperTiny => "whisper-tiny",
        /// Native Whisper tiny.en.
        WhisperTinyEn => "whisper-tiny.en",
        /// Native Whisper base, multilingual.
        WhisperBase => "whisper-base",
        /// Native Whisper base.en.
        WhisperBaseEn => "whisper-base.en",
        /// Native Whisper small, multilingual.
        WhisperSmall => "whisper-small",
        /// Native Whisper small.en.
        WhisperSmallEn => "whisper-small.en",
        /// Native Whisper distil-large-v3.5 (English).
        WhisperDistilLargeV35 => "whisper-distil-large-v3.5",
        /// Native Whisper distil-large-v3.
        WhisperDistilLargeV3 => "whisper-distil-large-v3",
        /// Native Whisper distil-large-v2 (English).
        WhisperDistilLargeV2 => "whisper-distil-large-v2",
        /// Native Whisper distil-medium.en.
        WhisperDistilMediumEn => "whisper-distil-medium.en",
        /// Native Whisper distil-small.en.
        WhisperDistilSmallEn => "whisper-distil-small.en",
        /// Native CrisperWhisper (a large-v3 fine-tune for verbatim text and word timing).
        WhisperCrisperwhisper => "whisper-crisperwhisper",
        /// Parakeet TDT 0.6B v3 on scriptrs (25 European languages).
        ParakeetTdt06bV3 => "parakeet-tdt-0_6b-v3",
        /// Parakeet TDT 0.6B v2 on scriptrs (English).
        ParakeetTdt06bV2 => "parakeet-tdt-0_6b-v2",
        /// Parakeet TDT-CTC 110M on scriptrs, its TDT head (English).
        ParakeetTdtCtc110m => "parakeet-tdt-ctc-110m",
        /// `Text.Classify`: toxic-bert (`ot-encoder`; model set `toxicity-en`).
        ToxicityEn => "toxicity-en",
        /// `Text.Classify`: multilingual-toxic-xlm-roberta (model set `toxicity-multi`).
        ToxicityMulti => "toxicity-multi",
        /// `Text.Rerank`: ms-marco-MiniLM-L6-v2 (model set `rerank-en`).
        RerankEn => "rerank-en",
        /// `Text.Rerank`: bge-reranker-v2-m3 (model set `rerank-multi`).
        RerankMulti => "rerank-multi",
        /// `Text.EmbedText`: all-MiniLM-L6-v2 (model set `embed-minilm-l6`).
        EmbedMinilmL6 => "embed-minilm-l6",
        /// `Text.Ner` and `Text.DetectPii`: spaCy en_core_web_sm on `ot-spacy` (set `spacy`).
        Spacy => "spacy",
        /// `Text.Ner` and `Text.DetectPii`'s `use_ner`: GLiNER-PII (model set `gliner-pii`).
        GlinerPii => "gliner-pii",
        /// Live: Nemotron Speech Streaming EN 0.6B at lookahead 0 (each lookahead a session runs
        /// at is its own model on the card; `live_stream::registry::model_id`).
        NemotronEnLookahead0 => "nemotron-speech-streaming-en-0_6b-lookahead-0",
        /// Live: Nemotron Speech Streaming EN 0.6B at lookahead 1.
        NemotronEnLookahead1 => "nemotron-speech-streaming-en-0_6b-lookahead-1",
        /// Live: Nemotron Speech Streaming EN 0.6B at lookahead 6.
        NemotronEnLookahead6 => "nemotron-speech-streaming-en-0_6b-lookahead-6",
        /// Live: Nemotron Speech Streaming EN 0.6B at lookahead 13.
        NemotronEnLookahead13 => "nemotron-speech-streaming-en-0_6b-lookahead-13",
        /// Live: Nemotron 3.5 ASR Streaming 0.6B at lookahead 0.
        Nemotron35Lookahead0 => "nemotron-3_5-asr-streaming-0_6b-lookahead-0",
        /// Live: Nemotron 3.5 ASR Streaming 0.6B at lookahead 3.
        Nemotron35Lookahead3 => "nemotron-3_5-asr-streaming-0_6b-lookahead-3",
        /// Live: Nemotron 3.5 ASR Streaming 0.6B at lookahead 6.
        Nemotron35Lookahead6 => "nemotron-3_5-asr-streaming-0_6b-lookahead-6",
        /// Live: Nemotron 3.5 ASR Streaming 0.6B at lookahead 13.
        Nemotron35Lookahead13 => "nemotron-3_5-asr-streaming-0_6b-lookahead-13",
    }
);

label_enum!(
    /// Why the registry unloaded a model (`ot_engine_model_evictions_total{reason}`).
    EvictionReasonLabel {
        /// Another model's load needed the room.
        Room => "room",
        /// Unused for longer than the idle limit.
        Idle => "idle",
        /// A unit's workspace needed the room.
        Workspace => "workspace",
    }
);

impl ModelLabel {
    /// The label of the model whose engine id is `id`, if a lane gave it one.
    #[must_use]
    pub fn from_id(id: &str) -> Option<Self> {
        Self::ALL.iter().copied().find(|l| l.as_str() == id)
    }
}

label_enum!(
    /// What a Whisper lane group spent a step on
    /// (`ot_engine_whisper_lane_group_steps_total{kind}`).
    WhisperStepKind {
        /// Feeding the prompt but its last token.
        Prompt => "prompt",
        /// Choosing tokens.
        Search => "search",
        /// Retired: the stepwise alignment of a decoded window, one token per step. The lane now aligns
        /// in one pass of rows, so the series stays and reads 0.
        Replay => "replay",
    }
);

label_enum!(
    /// How a model's persisted GEMM tune file was found when it loaded
    /// (`ot_engine_tune_file_total{outcome}`).
    TuneOutcome {
        /// No file: every product is tuned and the file written.
        Missing => "missing",
        /// The file matched the card, build, library and model, and its algorithms are used.
        Loaded => "loaded",
        /// The file was for another card, build, library or model, or unreadable: ignored and
        /// replaced, so the algorithms (and the output bits) may differ from the last start's.
        Stale => "stale",
    }
);

label_enum!(
    /// A part of a Whisper model's device-thread time around a lane check
    /// (`ot_engine_whisper_check_seconds{phase}`).
    WhisperCheckPhase {
        /// Queueing the step graphs and waiting for them.
        WaitGraph => "wait_graph",
        /// Reading the lane state and finished windows back.
        ReadState => "read_state",
        /// Handing finished windows on to be turned into results.
        Deliver => "deliver",
        /// Taking windows in on the host: placing their audio.
        Admit => "admit",
        /// The lane encoding the windows taken in and writing their groups.
        Encode => "encode",
        /// Log-mel features on the host.
        Featurise => "featurise",
    }
);

label_enum!(
    /// Why a model's load did not succeed (`ot_engine_model_load_failures_total{reason}`).
    LoadFailureLabel {
        /// The device allocator ran out, and evicting idle models did not make room.
        OutOfMemory => "out_of_memory",
        /// The VRAM budget could not make room within `admission.load_wait_s`.
        InsufficientMemory => "insufficient_memory",
        /// Missing files, a bad revision, a driver error.
        LoadFailed => "load_failed",
    }
);

label_enum!(
    /// A served role (`role` label): a `text.*` feature or a job stage's model.
    RoleLabel {
        /// `Text.EmbedText` and `/v1/embeddings`.
        TextEmbed => "text.embed",
        /// `Text.Rerank`.
        TextRerank => "text.rerank",
        /// `Text.Classify` (toxicity).
        TextClassify => "text.classify",
        /// `Text.Ner`.
        TextNer => "text.ner",
        /// `Text.DetectPii`.
        TextPii => "text.pii",
        /// `Text.Sentences`.
        TextSentences => "text.sentences",
        /// `Text.Stem`, `Text.Stopwords` and `Text.WordTokens`.
        TextLexical => "text.lexical",
        /// Speech recognition in jobs.
        JobsAsr => "jobs.asr",
        /// Diarization in jobs.
        JobsDiarize => "jobs.diarize",
        /// Word re-timing by forced alignment: in jobs and `MediaService.Align`.
        JobsAlign => "jobs.align",
    }
);

label_enum!(
    /// The state of a served role (`ot_engine_role_state{state}`).
    RoleStateLabel {
        /// Every model of the role can serve.
        Ready => "ready",
        /// The role serves, but a model of it could not load (or a configured set is missing).
        Degraded => "degraded",
        /// Configured, but no model of the role is served.
        Unavailable => "unavailable",
    }
);

label_enum!(
    /// An operation of a model (`op` label).
    ModelOp {
        /// Segmentation network.
        Segmentation => "segmentation",
        /// Embedding network.
        Embedding => "embedding",
        /// One diarization unit: segmentation, embedding, clustering (the diarization runner).
        Diarize => "diarize",
        /// One embed unit: a batch of windows (the embed runner).
        Embed => "embed",
        /// A Whisper encoder pass over a batch of windows, its device front end included.
        Encode => "encode",
        /// One round of Whisper decode steps up to a check.
        Decode => "decode",
        /// One window's Whisper alignment matrix.
        Align => "align",
        /// A text encoder forward pass over a batch of `Text` calls (classify, rerank, embed).
        TextEncode => "text_encode",
        /// spaCy's pipeline over a `Text.Ner` or `Text.DetectPii` call.
        TextNlp => "text_nlp",
        /// One Parakeet slice submitted to scriptrs' scheduler; its batch size is the slices on the
        /// device together when it was submitted (the launch group the live-open cap bounds).
        Slice => "slice",
    }
);

label_enum!(
    /// Phase of one model execution (`phase` label; Triton's compute input/infer/output).
    ModelPhase {
        /// Host to device, input preparation.
        Input => "input",
        /// The network.
        Infer => "infer",
        /// Device to host, output handling.
        Output => "output",
    }
);

label_enum!(
    /// Outcome of one model request (`ot_engine_model_request_total{outcome}`).
    ModelOutcome {
        /// Served.
        Success => "success",
        /// Failed.
        Failure => "failure",
        /// Refused by the batcher queue.
        Rejected => "rejected",
        /// Cancelled before it ran.
        Cancelled => "cancelled",
    }
);

label_enum!(
    /// Format of host PCM (`ot_engine_host_pcm_bytes{format}`).
    PcmFormatLabel {
        /// 16-bit integer samples.
        S16 => "s16",
        /// 32-bit float samples.
        F32 => "f32",
    }
);

label_enum!(
    /// Container family of a decoded source (`ot_engine_decode_first_audio_seconds{container}`).
    ContainerLabel {
        /// RIFF WAVE.
        Wav => "wav",
        /// MPEG audio.
        Mp3 => "mp3",
        /// ISO BMFF (mp4, m4a, mov).
        Mp4 => "mp4",
        /// Matroska and WebM.
        Matroska => "matroska",
        /// Ogg.
        Ogg => "ogg",
        /// FLAC.
        Flac => "flac",
        /// Anything else.
        Other => "other",
    }
);

label_enum!(
    /// Why a decoder child failed (`ot_engine_decode_failures_total{reason}`).
    DecodeFailure {
        /// The child exited or died of an unclassified signal.
        Exit => "exit",
        /// The CPU limit killed it.
        CpuLimit => "cpu_limit",
        /// It ran out of address space.
        MemoryLimit => "memory_limit",
        /// The seccomp filter killed it.
        Seccomp => "seccomp",
        /// It was silent for too long.
        Timeout => "timeout",
        /// It sent a frame the parent refuses.
        Protocol => "protocol",
    }
);

label_enum!(
    /// Where a playback session's picture comes from (`ot_engine_playback_sessions_total{path}`).
    PlaybackPath {
        /// The source's video packets, copied.
        Copy => "copy",
        /// At least one step (NVDEC, scale_cuda, NVENC) on the card.
        Gpu => "gpu",
        /// Everything on the CPU, audio-only renditions included.
        Cpu => "cpu",
    }
);

label_enum!(
    /// What a `playback_busy` answer ran out of (`ot_engine_playback_refusals_total{reason}`).
    PlaybackRefusal {
        /// Every job slot.
        Sessions => "sessions",
        /// The cache disk's free space.
        Disk => "disk",
        /// A GPU lease (NVENC session or VRAM).
        Encoder => "encoder",
    }
);

label_enum!(
    /// Why a playback session ran a step on the CPU that the card would have run
    /// (`ot_engine_playback_gpu_fallbacks_total{reason}`).
    PlaybackFallback {
        /// No card, or its ffmpeg's capabilities are not known yet.
        NoGpu => "no_gpu",
        /// The VRAM governor had no room.
        VramRefused => "vram_refused",
        /// No NVDEC for the source's codec or pixel format.
        NoNvdec => "no_nvdec",
        /// The source's picture is outside NVDEC's size range for its codec.
        NvdecLimits => "nvdec_limits",
        /// The ffmpeg has no NVENC.
        NoNvenc => "no_nvenc",
        /// Every NVENC session was open.
        NvencSessions => "nvenc_sessions",
        /// The ffmpeg has no scale_cuda.
        NoScaleCuda => "no_scale_cuda",
        /// A job on the card failed and the session re-ran on the CPU.
        GpuJobFailed => "gpu_job_failed",
    }
);

label_enum!(
    /// Whether a playback segment request found its segment cached
    /// (`ot_engine_playback_cache_requests_total{result}`).
    CacheResult {
        /// Cached.
        Hit => "hit",
        /// Not cached: a job writes it.
        Miss => "miss",
    }
);

label_enum!(
    /// What a VRAM figure measures (`ot_engine_vram_bytes{kind}`).
    VramKind {
        /// NVML: used on the card.
        NvmlUsed => "nvml_used",
        /// NVML: total on the card.
        NvmlTotal => "nvml_total",
        /// Leased for weights.
        LeasedWeights => "leased_weights",
        /// Leased for workspaces.
        LeasedWorkspace => "leased_workspace",
        /// Leased for device-resident indexes (the live voiceprint matrix).
        LeasedIndex => "leased_index",
        /// Held by other processes.
        External => "external",
        /// The default memory pool: held by live allocations.
        PoolUsed => "pool_used",
        /// The default memory pool: the high-water mark of `pool_used`.
        PoolUsedHigh => "pool_used_high",
        /// The default memory pool: held from the device, used or not.
        PoolReserved => "pool_reserved",
    }
);

label_enum!(
    /// The `engine` label: a live ASR engine kind.
    LiveEngine {
        /// The NVIDIA streaming model.
        NvidiaStreaming => "nvidia_streaming",
        /// Parakeet re-decode.
        Parakeet => "parakeet",
        /// Whisper re-decode.
        Whisper => "whisper",
    }
);

label_enum!(
    /// The `phase` label of `ot_engine_live_tick_seconds`: one streaming tick, in order.
    TickPhase {
        /// Moving each session's new audio into its stream (CPU features, a stream opened).
        Feed => "feed",
        /// The one batched model call over every stream that took audio.
        Process => "process",
        /// Reading each stream's tokens and sending its events.
        Answer => "answer",
    }
);

label_enum!(
    /// The `kind` label of `ot_engine_live_word_latency_seconds`: which event showed a word.
    WordKind {
        /// The first event that showed any text at the word's position.
        Partial => "partial",
        /// The `final` that committed it.
        Final => "final",
    }
);

label_enum!(
    /// The `state` label of `ot_engine_live_slots`.
    SlotState {
        /// Held by a session.
        Held => "held",
        /// Free.
        Free => "free",
    }
);

label_enum!(
    /// The `phase` label of `ot_engine_live_session_start_seconds`.
    StartPhase {
        /// Token signature, claims and `jti` burn.
        Verify => "verify",
        /// Slot reservation and opening the parts.
        Slot => "slot",
        /// Voiceprint index load.
        Index => "index",
    }
);

label_enum!(
    /// The `reason` label of `ot_engine_live_busy_total`.
    BusyLabel {
        /// No free sequence slot.
        LiveSlots => "live_slots",
        /// No VRAM.
        Vram => "vram",
        /// Model still loading.
        ModelLoading => "model_loading",
    }
);

label_value!(
    Class,
    RejectReason,
    StageName,
    TransferKind,
    HostMemory,
    Direction
);

/// One end of a pipeline edge: a stage, or the pipeline's result sink.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum EdgeEnd {
    /// A stage.
    Stage(StageName),
    /// The sink that hands the result back to the job.
    Result,
}

impl EdgeEnd {
    const fn as_str(self) -> &'static str {
        match self {
            Self::Stage(s) => s.as_str(),
            Self::Result => "result",
        }
    }
}

/// The `edge` label: `<from>_<to>`, both from closed enums (e.g. `decode_diarization`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct EdgeName {
    /// Producer side.
    pub from: StageName,
    /// Consumer side.
    pub to: EdgeEnd,
}

impl EncodeLabelValue for EdgeName {
    fn encode(&self, encoder: &mut LabelValueEncoder<'_>) -> Result<(), std::fmt::Error> {
        use std::fmt::Write;
        encoder.write_str(self.from.as_str())?;
        encoder.write_str("_")?;
        encoder.write_str(self.to.as_str())
    }
}

/// Defines a one-field label set.
macro_rules! label_set {
    ($name:ident { $($f:ident : $t:ty),+ }) => {
        /// Label set.
        #[derive(Debug, Clone, PartialEq, Eq, Hash, EncodeLabelSet)]
        pub struct $name { $(
            /// Label.
            pub $f: $t
        ),+ }
    };
}

label_set!(OutcomeLabels {
    outcome: JobOutcome
});
label_set!(StageLabels { stage: StageName });
label_set!(EdgeLabels { edge: EdgeName });
label_set!(ClassLabels { class: Class });
label_set!(ReasonLabels {
    reason: RejectReason
});
label_set!(JobKindLabels { kind: JobKind });
label_set!(TransferLabels { kind: TransferKind });
label_set!(CopyLabels {
    direction: Direction,
    stage: StageName,
    memory: HostMemory
});
label_set!(FormatLabels {
    format: PcmFormatLabel
});
label_set!(DecodeFailureLabels {
    reason: DecodeFailure
});
label_set!(ContainerLabels {
    container: ContainerLabel
});
label_set!(ModelClassLabels {
    model: ModelLabel,
    class: Class
});
label_set!(ModelOpPhaseLabels {
    model: ModelLabel,
    op: ModelOp,
    phase: ModelPhase
});
label_set!(ModelOpLabels {
    model: ModelLabel,
    op: ModelOp
});
label_set!(ModelOutcomeLabels {
    model: ModelLabel,
    outcome: ModelOutcome
});
label_set!(ModelLabels { model: ModelLabel });
label_set!(ModelEvictionLabels {
    model: ModelLabel,
    reason: EvictionReasonLabel
});
label_set!(ModelFailureLabels {
    model: ModelLabel,
    reason: LoadFailureLabel
});
label_set!(WhisperStepLabels {
    model: ModelLabel,
    kind: WhisperStepKind
});
label_set!(TuneFileLabels {
    model: ModelLabel,
    outcome: TuneOutcome
});
label_set!(WhisperCheckLabels {
    model: ModelLabel,
    phase: WhisperCheckPhase
});
label_set!(RoleStateLabels {
    role: RoleLabel,
    state: RoleStateLabel
});
label_set!(VramLabels { kind: VramKind });
label_set!(PlaybackPathLabels { path: PlaybackPath });
label_set!(PlaybackRefusalLabels {
    reason: PlaybackRefusal
});
label_set!(PlaybackFallbackLabels {
    reason: PlaybackFallback
});
label_set!(CacheResultLabels {
    result: CacheResult
});

label_set!(EngineLabels { engine: LiveEngine });
label_set!(TickLabels {
    engine: LiveEngine,
    phase: TickPhase
});
label_set!(WordLabels {
    engine: LiveEngine,
    kind: WordKind
});
label_set!(SlotLabels {
    engine: LiveEngine,
    state: SlotState
});
label_set!(PhaseLabels { phase: StartPhase });
label_set!(BusyLabels { reason: BusyLabel });
label_set!(SchedAdjustLabels {
    direction: SchedDirection
});

/// Labels of `ot_engine_config_info` (the one string-labelled metric; see module docs).
#[derive(Debug, Clone, PartialEq, Eq, Hash, EncodeLabelSet)]
pub struct ConfigInfo {
    /// Active GPU profile name.
    pub profile: String,
    /// SHA-256 of the effective configuration.
    pub config_sha256: String,
    /// Engine version.
    pub engine_version: String,
}
