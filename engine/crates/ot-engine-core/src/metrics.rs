//! The engine's Prometheus registry: every metric of wave-1 plan §2.5, with typed label sets.
//!
//! Label values are Rust enums (never free strings), the discipline of
//! `backend/app/core/stage_timing.py` and [MP §3.9]. The one exception is
//! `ot_engine_config_info`, an info metric whose labels are the profile name, the config hash
//! and the version (a single series, set once at start).
//!
//! Families with a small label space are initialised to zero for every value at start, so a
//! dashboard sees a series before the first event (Prometheus "Instrumentation" best practices,
//! "Avoid missing metrics"). Edge and PCIe-copy families are created when a pipeline or a
//! transfer site first uses them.
//!
//! Docs: prometheus-client 0.26.0 (`Registry`, `Family`, `EncodeLabelSet`,
//! `encoding::prometheus_text::encode`); <https://prometheus.io/docs/practices/instrumentation/>.

use std::sync::atomic::{AtomicI64, AtomicU64};

use prometheus_client::encoding::{EncodeLabelSet, EncodeLabelValue, LabelValueEncoder};
use prometheus_client::metrics::counter::Counter;
use prometheus_client::metrics::family::{Family, MetricConstructor};
use prometheus_client::metrics::gauge::Gauge;
use prometheus_client::metrics::histogram::{Histogram, exponential_buckets};
use prometheus_client::metrics::info::Info;
use prometheus_client::registry::Registry;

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
    /// A loaded model (`model` label). Lanes add a variant with the model they load.
    ModelLabel {
        /// speakrs with the pyannote community-1 weights (segmentation + WeSpeaker).
        SpeakrsCommunity1 => "speakrs-community1",
        /// Native Whisper large-v3-turbo (`ot-whisper`).
        WhisperLargeV3Turbo => "whisper-large-v3-turbo",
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
    }
);

label_enum!(
    /// An operation of a model (`op` label).
    ModelOp {
        /// Segmentation network.
        Segmentation => "segmentation",
        /// Embedding network.
        Embedding => "embedding",
        /// One diarization unit: segmentation, embedding, clustering (L1-E's runner).
        Diarize => "diarize",
        /// One embed unit: a batch of windows (L1-E's runner).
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
        /// Held by other processes.
        External => "external",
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

/// A histogram constructor with a fixed bucket set (a `fn` pointer, so families stay `Clone`).
#[derive(Clone, Copy)]
pub struct Buckets(fn() -> Histogram);

impl MetricConstructor<Histogram> for Buckets {
    fn new_metric(&self) -> Histogram {
        (self.0)()
    }
}

fn seconds_buckets() -> Histogram {
    // 5 ms .. ~11 min, doubling.
    Histogram::new(exponential_buckets(0.005, 2.0, 18))
}
fn fast_seconds_buckets() -> Histogram {
    // 0.5 ms .. ~16 s, doubling.
    Histogram::new(exponential_buckets(0.0005, 2.0, 16))
}
fn first_audio_buckets() -> Histogram {
    // 10 ms .. ~20 s, doubling.
    Histogram::new(exponential_buckets(0.01, 2.0, 12))
}
fn rtf_buckets() -> Histogram {
    // 1x .. 8192x real time.
    Histogram::new(exponential_buckets(1.0, 2.0, 14))
}
fn batch_buckets() -> Histogram {
    // 1 .. 512 items.
    Histogram::new(exponential_buckets(1.0, 2.0, 10))
}

type HistFamily<L> = Family<L, Histogram, Buckets>;
type FloatGauge = Gauge<f64, AtomicU64>;
type FloatCounter = Counter<f64, AtomicU64>;

/// Every engine metric (wave-1 plan §2.5). Cheap to share behind an `Arc`; each field is a
/// handle that clones to the same series.
#[derive(Debug)]
pub struct EngineMetrics {
    registry: Registry,
    /// `ot_engine_jobs_total{outcome}`.
    pub jobs: Family<OutcomeLabels, Counter>,
    /// `ot_engine_stage_seconds{stage}`.
    pub stage_seconds: HistFamily<StageLabels>,
    /// `ot_engine_stage_inflight{stage}`.
    pub stage_inflight: Family<StageLabels, Gauge>,
    /// `ot_engine_edge_depth{edge}`.
    pub edge_depth: Family<EdgeLabels, Gauge>,
    /// `ot_engine_edge_blocked_seconds_total{edge}`.
    pub edge_blocked_seconds: Family<EdgeLabels, FloatCounter>,
    /// `ot_engine_queue_depth{class}`.
    pub queue_depth: Family<ClassLabels, Gauge>,
    /// `ot_engine_admission_rejections_total{reason}`.
    pub admission_rejections: Family<ReasonLabels, Counter>,
    /// `ot_engine_inflight_audio_seconds`.
    pub inflight_audio_seconds: FloatGauge,
    /// `ot_engine_deferred_release_audio_seconds`.
    pub deferred_release_audio_seconds: FloatGauge,
    /// `ot_engine_job_rtf{kind}`.
    pub job_rtf: HistFamily<JobKindLabels>,
    /// `ot_engine_h2d_bytes_total{kind}`.
    pub h2d_bytes: Family<TransferLabels, Counter>,
    /// `ot_engine_d2h_bytes_total{kind}`.
    pub d2h_bytes: Family<TransferLabels, Counter>,
    /// `ot_engine_pcie_copies_total{direction,stage,memory}`.
    pub pcie_copies: Family<CopyLabels, Counter>,
    /// `ot_engine_host_pcm_bytes{format}`.
    pub host_pcm_bytes: Family<FormatLabels, Gauge>,
    /// `ot_engine_decode_first_audio_seconds{container}`.
    pub decode_first_audio_seconds: HistFamily<ContainerLabels>,
    /// `ot_engine_decode_read_bytes_total`.
    pub decode_read_bytes: Counter,
    /// `ot_engine_decode_object_bytes_total`.
    pub decode_object_bytes: Counter,
    /// `ot_engine_decode_failures_total{reason}`.
    pub decode_failures: Family<DecodeFailureLabels, Counter>,
    /// `ot_engine_decode_unreaped_children`: decoder children that outlived their session and
    /// are still running; above 0 the engine is degraded (their capacity stays held).
    pub decode_unreaped_children: Gauge,
    /// `ot_engine_decode_audio_seconds_total`.
    pub decode_audio_seconds: FloatCounter,
    /// `ot_engine_decode_wall_seconds_total`.
    pub decode_wall_seconds: FloatCounter,
    /// `ot_engine_model_queue_seconds{model,class}`.
    pub model_queue_seconds: HistFamily<ModelClassLabels>,
    /// `ot_engine_model_compute_seconds{model,op,phase}`.
    pub model_compute_seconds: HistFamily<ModelOpPhaseLabels>,
    /// `ot_engine_model_batch_size{model,op}`.
    pub model_batch_size: HistFamily<ModelOpLabels>,
    /// `ot_engine_model_inference_count_total{model,op}`.
    pub model_inference_count: Family<ModelOpLabels, Counter>,
    /// `ot_engine_model_exec_count_total{model,op}`.
    pub model_exec_count: Family<ModelOpLabels, Counter>,
    /// `ot_engine_model_pending{model,class}`.
    pub model_pending: Family<ModelClassLabels, Gauge>,
    /// `ot_engine_model_request_total{model,outcome}`.
    pub model_request: Family<ModelOutcomeLabels, Counter>,
    /// `ot_engine_model_loaded{model}`.
    pub model_loaded: Family<ModelLabels, Gauge>,
    /// `ot_engine_vram_bytes{kind}`.
    pub vram_bytes: Family<VramLabels, Gauge>,
    /// `ot_engine_vram_lease_error_bytes{model}`.
    pub vram_lease_error_bytes: Family<ModelLabels, Gauge>,
    /// `ot_engine_vram_overrun_total{model}`: an external allocator held more than 10% over
    /// its declared lease (wave-2 plan section 5.3).
    pub vram_overrun: Family<ModelLabels, Counter>,
    /// `ot_engine_gpu_utilization_ratio` (0.0–1.0).
    pub gpu_utilization_ratio: FloatGauge,
    /// `ot_engine_gpu_memory_used_bytes`.
    pub gpu_memory_used_bytes: Gauge<i64, AtomicI64>,
    /// `ot_engine_playback_sessions_total{path}`.
    pub playback_sessions: Family<PlaybackPathLabels, Counter>,
    /// `ot_engine_playback_restarts_total`: jobs replaced by one at another segment (seeks).
    pub playback_restarts: Counter,
    /// `ot_engine_playback_init_mismatches_total`: restarted jobs whose init did not match.
    pub playback_init_mismatches: Counter,
    /// `ot_engine_playback_cache_requests_total{result}`.
    pub playback_cache_requests: Family<CacheResultLabels, Counter>,
    /// `ot_engine_playback_cache_evictions_total`: file directories the sweeper evicted.
    pub playback_cache_evictions: Counter,
    /// `ot_engine_playback_refusals_total{reason}`.
    pub playback_refusals: Family<PlaybackRefusalLabels, Counter>,
    /// `ot_engine_playback_gpu_fallbacks_total{reason}`.
    pub playback_gpu_fallbacks: Family<PlaybackFallbackLabels, Counter>,
}

impl EngineMetrics {
    /// Registers every metric under `ot_engine_` and sets `ot_engine_config_info`.
    #[must_use]
    pub fn new(info: ConfigInfo) -> Self {
        let mut registry = Registry::with_prefix("ot_engine");
        let m = Self::unregistered();
        m.register(&mut registry, info);
        m.prefill();
        Self { registry, ..m }
    }

    fn unregistered() -> Self {
        Self {
            registry: Registry::default(),
            jobs: Family::default(),
            stage_seconds: Family::new_with_constructor(Buckets(seconds_buckets)),
            stage_inflight: Family::default(),
            edge_depth: Family::default(),
            edge_blocked_seconds: Family::default(),
            queue_depth: Family::default(),
            admission_rejections: Family::default(),
            inflight_audio_seconds: FloatGauge::default(),
            deferred_release_audio_seconds: FloatGauge::default(),
            job_rtf: Family::new_with_constructor(Buckets(rtf_buckets)),
            h2d_bytes: Family::default(),
            d2h_bytes: Family::default(),
            pcie_copies: Family::default(),
            host_pcm_bytes: Family::default(),
            decode_first_audio_seconds: Family::new_with_constructor(Buckets(first_audio_buckets)),
            decode_read_bytes: Counter::default(),
            decode_object_bytes: Counter::default(),
            decode_failures: Family::default(),
            decode_unreaped_children: Gauge::default(),
            decode_audio_seconds: FloatCounter::default(),
            decode_wall_seconds: FloatCounter::default(),
            model_queue_seconds: Family::new_with_constructor(Buckets(fast_seconds_buckets)),
            model_compute_seconds: Family::new_with_constructor(Buckets(fast_seconds_buckets)),
            model_batch_size: Family::new_with_constructor(Buckets(batch_buckets)),
            model_inference_count: Family::default(),
            model_exec_count: Family::default(),
            model_pending: Family::default(),
            model_request: Family::default(),
            model_loaded: Family::default(),
            vram_bytes: Family::default(),
            vram_lease_error_bytes: Family::default(),
            vram_overrun: Family::default(),
            gpu_utilization_ratio: FloatGauge::default(),
            gpu_memory_used_bytes: Gauge::default(),
            playback_sessions: Family::default(),
            playback_restarts: Counter::default(),
            playback_init_mismatches: Counter::default(),
            playback_cache_requests: Family::default(),
            playback_cache_evictions: Counter::default(),
            playback_refusals: Family::default(),
            playback_gpu_fallbacks: Family::default(),
        }
    }

    fn register(&self, r: &mut Registry, info: ConfigInfo) {
        self.register_pipeline(r);
        self.register_decode(r);
        self.register_models(r);
        self.register_gpu(r);
        self.register_playback(r);
        r.register(
            "config",
            "Active profile, config hash and engine version",
            Info::new(info),
        );
    }

    fn register_pipeline(&self, r: &mut Registry) {
        r.register("jobs", "Jobs ended, by outcome", self.jobs.clone());
        r.register(
            "stage_seconds",
            "Seconds spent in each pipeline stage",
            self.stage_seconds.clone(),
        );
        r.register(
            "stage_inflight",
            "Envelopes being processed by each stage",
            self.stage_inflight.clone(),
        );
        r.register(
            "edge_depth",
            "Items waiting on each pipeline edge",
            self.edge_depth.clone(),
        );
        r.register(
            "edge_blocked_seconds",
            "Seconds producers spent blocked on a full edge",
            self.edge_blocked_seconds.clone(),
        );
        r.register(
            "queue_depth",
            "Jobs waiting in the admission queue, by class",
            self.queue_depth.clone(),
        );
        r.register(
            "admission_rejections",
            "Requests refused by admission, by reason",
            self.admission_rejections.clone(),
        );
        r.register(
            "inflight_audio_seconds",
            "Audio-seconds admitted and not yet released",
            self.inflight_audio_seconds.clone(),
        );
        r.register(
            "deferred_release_audio_seconds",
            "Audio-seconds of ended jobs still held by an uninterruptible unit",
            self.deferred_release_audio_seconds.clone(),
        );
        r.register(
            "job_rtf",
            "Real-time factor of finished jobs (audio seconds per wall second)",
            self.job_rtf.clone(),
        );
        r.register(
            "h2d_bytes",
            "Bytes copied host to device, by kind",
            self.h2d_bytes.clone(),
        );
        r.register(
            "d2h_bytes",
            "Bytes copied device to host, by kind",
            self.d2h_bytes.clone(),
        );
        r.register(
            "pcie_copies",
            "PCIe copies issued, by direction, stage and host memory",
            self.pcie_copies.clone(),
        );
        r.register(
            "host_pcm_bytes",
            "Host PCM bytes held, by sample format",
            self.host_pcm_bytes.clone(),
        );
    }

    fn register_decode(&self, r: &mut Registry) {
        r.register(
            "decode_first_audio_seconds",
            "Seconds from job start to the first decoded audio",
            self.decode_first_audio_seconds.clone(),
        );
        r.register(
            "decode_read_bytes",
            "Source bytes read by the decoder",
            self.decode_read_bytes.clone(),
        );
        r.register(
            "decode_object_bytes",
            "Total size of the source objects decoded",
            self.decode_object_bytes.clone(),
        );
        r.register(
            "decode_failures",
            "Decoder children that failed, by reason",
            self.decode_failures.clone(),
        );
        r.register(
            "decode_unreaped_children",
            "Decoder children still running after their session ended",
            self.decode_unreaped_children.clone(),
        );
        r.register(
            "decode_audio_seconds",
            "Audio seconds decoded",
            self.decode_audio_seconds.clone(),
        );
        r.register(
            "decode_wall_seconds",
            "Wall seconds spent decoding",
            self.decode_wall_seconds.clone(),
        );
    }

    fn register_models(&self, r: &mut Registry) {
        r.register(
            "model_queue_seconds",
            "Seconds a model request waited in its batcher",
            self.model_queue_seconds.clone(),
        );
        r.register(
            "model_compute_seconds",
            "Seconds of one model execution, by phase",
            self.model_compute_seconds.clone(),
        );
        r.register(
            "model_batch_size",
            "Items per model execution",
            self.model_batch_size.clone(),
        );
        r.register(
            "model_inference_count",
            "Items a model has processed",
            self.model_inference_count.clone(),
        );
        r.register(
            "model_exec_count",
            "Model executions (batches)",
            self.model_exec_count.clone(),
        );
        r.register(
            "model_pending",
            "Model requests waiting, by class",
            self.model_pending.clone(),
        );
        r.register(
            "model_request",
            "Model requests ended, by outcome",
            self.model_request.clone(),
        );
        r.register(
            "model_loaded",
            "1 when the model is loaded and ready",
            self.model_loaded.clone(),
        );
    }

    fn register_gpu(&self, r: &mut Registry) {
        r.register("vram_bytes", "VRAM bytes, by kind", self.vram_bytes.clone());
        r.register(
            "vram_lease_error_bytes",
            "Measured VRAM minus leased VRAM, per model",
            self.vram_lease_error_bytes.clone(),
        );
        r.register(
            "vram_overrun",
            "External allocators that held more than 10% over their declared VRAM, per model",
            self.vram_overrun.clone(),
        );
        r.register(
            "gpu_utilization_ratio",
            "GPU utilisation from NVML, 0 to 1",
            self.gpu_utilization_ratio.clone(),
        );
        r.register(
            "gpu_memory_used_bytes",
            "GPU memory used from NVML",
            self.gpu_memory_used_bytes.clone(),
        );
    }

    fn register_playback(&self, r: &mut Registry) {
        r.register(
            "playback_sessions",
            "Playback sessions started, by where their picture comes from",
            self.playback_sessions.clone(),
        );
        r.register(
            "playback_restarts",
            "Playback jobs replaced by one at another segment",
            self.playback_restarts.clone(),
        );
        r.register(
            "playback_init_mismatches",
            "Restarted playback jobs whose init segment did not match the cached one",
            self.playback_init_mismatches.clone(),
        );
        r.register(
            "playback_cache_requests",
            "Playback segment requests, by whether the segment was cached",
            self.playback_cache_requests.clone(),
        );
        r.register(
            "playback_cache_evictions",
            "Playback cache file directories evicted",
            self.playback_cache_evictions.clone(),
        );
        r.register(
            "playback_refusals",
            "Playback requests answered busy, by what ran out",
            self.playback_refusals.clone(),
        );
        r.register(
            "playback_gpu_fallbacks",
            "Playback sessions that ran a step on the CPU instead of the card, by reason",
            self.playback_gpu_fallbacks.clone(),
        );
    }

    /// Creates the zero series of every small label space (module docs).
    fn prefill(&self) {
        for &outcome in JobOutcome::ALL {
            drop(self.jobs.get_or_create(&OutcomeLabels { outcome }));
        }
        for &stage in StageName::ALL {
            drop(self.stage_seconds.get_or_create(&StageLabels { stage }));
            drop(self.stage_inflight.get_or_create(&StageLabels { stage }));
        }
        for class in Class::ALL {
            drop(self.queue_depth.get_or_create(&ClassLabels { class }));
        }
        for &reason in RejectReason::ALL {
            drop(
                self.admission_rejections
                    .get_or_create(&ReasonLabels { reason }),
            );
        }
        for &kind in JobKind::ALL {
            drop(self.job_rtf.get_or_create(&JobKindLabels { kind }));
        }
        for &kind in TransferKind::ALL {
            drop(self.h2d_bytes.get_or_create(&TransferLabels { kind }));
            drop(self.d2h_bytes.get_or_create(&TransferLabels { kind }));
        }
        for &format in PcmFormatLabel::ALL {
            drop(self.host_pcm_bytes.get_or_create(&FormatLabels { format }));
        }
        for &reason in DecodeFailure::ALL {
            drop(
                self.decode_failures
                    .get_or_create(&DecodeFailureLabels { reason }),
            );
        }
        for &kind in VramKind::ALL {
            drop(self.vram_bytes.get_or_create(&VramLabels { kind }));
        }
        self.prefill_playback();
        self.prefill_models();
    }

    fn prefill_playback(&self) {
        for &path in PlaybackPath::ALL {
            drop(
                self.playback_sessions
                    .get_or_create(&PlaybackPathLabels { path }),
            );
        }
        for &result in CacheResult::ALL {
            drop(
                self.playback_cache_requests
                    .get_or_create(&CacheResultLabels { result }),
            );
        }
        for &reason in PlaybackRefusal::ALL {
            drop(
                self.playback_refusals
                    .get_or_create(&PlaybackRefusalLabels { reason }),
            );
        }
        for &reason in PlaybackFallback::ALL {
            drop(
                self.playback_gpu_fallbacks
                    .get_or_create(&PlaybackFallbackLabels { reason }),
            );
        }
    }

    fn prefill_models(&self) {
        for &model in ModelLabel::ALL {
            drop(self.model_loaded.get_or_create(&ModelLabels { model }));
            drop(self.vram_overrun.get_or_create(&ModelLabels { model }));
            for &outcome in ModelOutcome::ALL {
                drop(
                    self.model_request
                        .get_or_create(&ModelOutcomeLabels { model, outcome }),
                );
            }
            for &op in ModelOp::ALL {
                drop(
                    self.model_inference_count
                        .get_or_create(&ModelOpLabels { model, op }),
                );
                drop(
                    self.model_exec_count
                        .get_or_create(&ModelOpLabels { model, op }),
                );
            }
            for class in Class::ALL {
                drop(
                    self.model_pending
                        .get_or_create(&ModelClassLabels { model, class }),
                );
            }
        }
    }

    /// Renders the Prometheus text exposition format (version 0.0.4).
    ///
    /// # Errors
    ///
    /// Only when formatting into the `String` fails, which the encoder reports as
    /// [`std::fmt::Error`].
    pub fn render(&self) -> Result<String, std::fmt::Error> {
        let mut out = String::new();
        prometheus_client::encoding::prometheus_text::encode(&mut out, &self.registry)?;
        Ok(out)
    }

    /// The `Content-Type` of [`Self::render`]'s output.
    pub const CONTENT_TYPE: &'static str =
        prometheus_client::encoding::prometheus_text::CONTENT_TYPE;
}

impl Default for EngineMetrics {
    fn default() -> Self {
        Self::new(ConfigInfo {
            profile: String::new(),
            config_sha256: String::new(),
            engine_version: env!("CARGO_PKG_VERSION").to_owned(),
        })
    }
}
