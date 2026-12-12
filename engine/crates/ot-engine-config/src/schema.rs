//! The typed engine configuration. Every struct rejects unknown keys, so a
//! misspelt key fails at start instead of being ignored. There are no serde defaults: a missing
//! key is an error, and `config/defaults.toml` is the one place that documents every field.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

use crate::resolvable::Resolvable;

pub use crate::fleet_schema::*;
pub use crate::live_schema::*;
pub use crate::mirror_schema::*;
pub use crate::models_schema::*;

/// The whole engine configuration.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EngineConfig {
    /// Card, VRAM budget and kernel tier.
    pub gpu: GpuConfig,
    /// Admission control.
    pub admission: AdmissionConfig,
    /// Stage DAG edge capacities.
    pub pipeline: PipelineConfig,
    /// The sandboxed decoder.
    pub decode: DecodeConfig,
    /// Scratch directories.
    pub scratch: ScratchConfig,
    /// Listeners and result handling.
    pub server: ServerConfig,
    /// Internal authentication (a file path, never a secret).
    pub auth: AuthConfig,
    /// Graceful shutdown.
    pub shutdown: ShutdownConfig,
    /// The record this engine advertises when a deployment runs several engines.
    pub fleet: FleetConfig,
    /// The model and kernel-cache mirror other engines start from.
    pub mirror: MirrorConfig,
    /// Metrics and logs.
    pub observability: ObservabilityConfig,
    /// The model registry's load and evict policy.
    pub registry: RegistryConfig,
    /// Per-model placement and batching.
    pub models: ModelsConfig,
    /// The voice activity model every ASR job is windowed with.
    pub vad: VadConfig,
    /// Language identification, which routes a job to Parakeet or to Whisper.
    pub lid: LidConfig,
    /// The `Text` service: roles and admission.
    pub text: TextConfig,
    /// The CPU the engine may take from the machine it shares.
    pub cpu: CpuConfig,
    /// The OpenAI-compatible transcription facade.
    pub openai: OpenAiConfig,
    /// On-demand HLS playback: cache and session bounds.
    pub playback: PlaybackConfig,
    /// Live sessions.
    pub live: LiveConfig,
    /// Which models this engine offers.
    pub catalog: CatalogConfig,
}

/// The catalog profile floor: which models a job may name (the Python catalog's `PROFILES`).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CatalogConfig {
    /// The profile every job is held to; a job may ask for `hosted` on top of `self_hosted`,
    /// never the other way round.
    pub profile: CatalogProfile,
}

/// Which models an engine offers.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CatalogProfile {
    /// Every compatible model, restricted ones included.
    SelfHosted,
    /// Only models whose licence allows commercial use.
    Hosted,
}

impl EngineConfig {
    /// The directory an OpenAI-facade upload is spooled to: `openai.upload_dir` when set, else
    /// `uploads` under `scratch.spool_dir`.
    #[must_use]
    pub fn openai_upload_dir(&self) -> String {
        self.openai.upload_dir.clone().unwrap_or_else(|| {
            std::path::Path::new(&self.scratch.spool_dir)
                .join("uploads")
                .display()
                .to_string()
        })
    }
}

/// `POST /v1/audio/transcriptions` (the OpenAI-compatible facade).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct OpenAiConfig {
    /// Where an uploaded file is spooled while its job runs. Unset: `<scratch.spool_dir>/uploads`,
    /// so moving the spool moves the uploads with it; read it through
    /// [`EngineConfig::openai_upload_dir`].
    #[serde(default)]
    pub upload_dir: Option<String>,
    /// Largest file accepted, bytes.
    pub max_upload_bytes: u64,
}

/// The CPU budget: how much of the machine the engine's own threads take and at which
/// priority. `profile` picks one of the two budgets; both are always written out, so an
/// operator changes one number of one profile without restating the other.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CpuConfig {
    /// Which budget applies.
    pub profile: CpuProfile,
    /// The budget of a dedicated host or a pod with its own CPU limit.
    pub server: CpuBudgetConfig,
    /// The budget of a laptop or workstation a person is using.
    pub desktop: CpuBudgetConfig,
}

/// Which CPU budget applies.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum CpuProfile {
    /// `[cpu.server]`.
    Server,
    /// `[cpu.desktop]`.
    Desktop,
}

/// One CPU budget.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CpuBudgetConfig {
    /// Share of the cores the process may run on that its own CPU threads use (0 to 1).
    pub cores_share: f64,
    /// Scheduling niceness of every engine thread (0 normal to 19 lowest).
    pub nice: u8,
    /// Backfill calls each `Text` role runs at once, always; 0 throttles backfill only while
    /// audio work is in flight.
    pub backfill_max_running: u32,
}

/// On-demand HLS playback.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PlaybackConfig {
    /// The cache root, wiped at start.
    pub cache_dir: String,
    /// Largest total size of the cache, GiB.
    pub cache_max_gib: u64,
    /// New playback work is refused while the cache's file system has less free space, GiB
    /// (0: no floor).
    pub cache_min_free_gib: u64,
    /// A file with no request for this long is evicted, seconds.
    pub cache_idle_ttl_s: u64,
    /// Largest source spooled, MiB.
    pub source_max_mib: u64,
    /// Length of one segment, seconds.
    pub segment_s: u32,
    /// Transcode jobs at once.
    pub max_sessions: u32,
    /// Segments past a job's position that restart it.
    pub restart_gap_segments: u32,
    /// Segments a job may run ahead of the last request.
    pub ahead_segments: u32,
    /// Idle time that ends a session's job, seconds.
    pub session_idle_s: u64,
    /// Idle time that forgets a session, seconds.
    pub session_ttl_s: u64,
    /// Longest wait of a playlist request, seconds.
    pub manifest_wait_s: u64,
    /// Longest wait of a segment request, seconds.
    pub segment_wait_s: u64,
    /// Largest MP4 box from the child, MiB.
    pub max_box_mib: u64,
    /// Largest segment, MiB.
    pub max_segment_mib: u64,
    /// Longest segment of a copy rendition, seconds; a source with keyframes further apart is
    /// transcoded instead.
    pub copy_max_segment_s: u32,
    /// NVENC sessions open at once (the driver's own cap on consumer cards is 8, lower on
    /// older ones).
    pub nvenc_max_sessions: u32,
    /// VRAM leased from the governor for one session that encodes on the card (NVENC, with or
    /// without NVDEC), MiB.
    pub nvenc_session_mib: u64,
    /// VRAM leased for one session that only decodes on the card (NVDEC, libx264), MiB.
    pub nvdec_session_mib: u64,
    /// Encoder threads of one job.
    pub threads_per_session: u32,
    /// CPU seconds per remaining media second of a job.
    pub cpu_rt_factor: f64,
    /// Address-space limit of a playback child, MiB.
    pub address_space_mib: u64,
    /// Address-space limit of a playback child that opens the card, MiB: the CUDA driver
    /// reserves address space when it initialises.
    pub gpu_address_space_mib: u64,
    /// Niceness of a playback child (0 to 19): background work next to live transcription.
    pub nice: u32,
}

/// The Silero VAD the ASR stage runs (`ot-engine-vad`, native Rust).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct VadConfig {
    /// faster-whisper 1.2.1's `silero_vad_v6.onnx`, checked by sha256 when it loads.
    pub model: String,
    /// Where a batch job's scan runs. Live sessions always scan on the CPU.
    pub device: VadDevice,
}

/// Where the batch VAD scan runs.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum VadDevice {
    /// The CPU port on the VAD's own thread pools: the reference, and every host without a card.
    Cpu,
    /// The card the process sees as ordinal 0: the STFT on the CPU, the encoder products and the
    /// recurrence on the device, the CPU's probabilities to within FP32 rounding.
    Cuda,
}

/// Language-ID routing: Parakeet runs only for a language it has, so a
/// job that could run on it is first checked with Whisper's language identification.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LidConfig {
    /// A language counts as identified when its probability is at least this; below it the job
    /// goes to Whisper (`auto`) or follows the request's `on_unsupported`.
    pub min_confidence: f32,
    /// Probes spread over the recording that can overturn a route to Parakeet (the job moves to
    /// Whisper when most of them name a language outside Parakeet's set); 0 for none.
    pub verify_probes: u32,
}

/// The `Text` service.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct TextConfig {
    /// The capabilities this process serves: `["all"]` (every one the build has a backend for,
    /// the single-host shape) or role names (a separately scaled service); empty serves none.
    pub roles: Vec<TextRole>,
    /// Calls each admission class may queue per role before `RESOURCE_EXHAUSTED`.
    pub queue_size: u32,
    /// Calls each role runs at once.
    pub workers: u32,
    /// The models root the text sets were pulled into (`<models_dir>/<set dir>/<revision>/`).
    pub models_dir: String,
    /// Model sets (as named in the model manifest) served by `Text.Classify`.
    pub classify: Vec<String>,
    /// Model sets served by `Text.Rerank`.
    pub rerank: Vec<String>,
    /// Model sets served by `Text.EmbedText` and `POST /v1/embeddings`.
    pub embed: Vec<String>,
    /// GLiNER span sets served by `Text.Ner` and used by `Text.DetectPii`'s `use_ner`.
    pub ner: Vec<String>,
    /// The spaCy set `Text.Ner` and `Text.DetectPii` run on; empty for none.
    pub spacy: String,
    /// NLTK's `punkt_tab` directory (a directory per language) `Text.Sentences` reads; empty for
    /// none.
    pub punkt_dir: String,
    /// Where the encoders run.
    pub device: TextDevice,
    /// Calls one encoder forward pass may join (the dynamic batcher's cap).
    pub max_batch: u32,
    /// How long the oldest queued call waits for others to join its batch, in microseconds.
    pub max_queue_delay_us: u32,
    /// An encoder unused this long gives its memory back, in seconds; 0 keeps it until another
    /// model needs the room.
    pub idle_evict_s: u64,
    /// Threads of the CPU pool spaCy and the PII analyzer run on. With `device` = `cpu` the
    /// encoders run on the engine's one CPU compute pool, sized by `[cpu]`.
    pub cpu_threads: u32,
}

/// Where the `Text` encoders run.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum TextDevice {
    /// The card the process sees as ordinal 0, FP16 weights on the engine's kernels.
    #[serde(rename = "cuda")]
    Cuda,
    /// The host, FP32 weights, on the native CPU backend.
    #[serde(rename = "cpu")]
    Cpu,
}

/// A `Text` role, named by its contract feature, or `all`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
pub enum TextRole {
    /// Every role the build has a backend for.
    #[serde(rename = "all")]
    All,
    /// `Text.Classify`.
    #[serde(rename = "text.classify")]
    Classify,
    /// `Text.Rerank`.
    #[serde(rename = "text.rerank")]
    Rerank,
    /// `Text.EmbedText` and `POST /v1/embeddings`.
    #[serde(rename = "text.embed")]
    Embed,
    /// `Text.Ner`.
    #[serde(rename = "text.ner")]
    Ner,
    /// `Text.DetectPii`.
    #[serde(rename = "text.pii")]
    Pii,
    /// `Text.Sentences`.
    #[serde(rename = "text.sentences")]
    Sentences,
    /// `Text.Stem`, `Text.Stopwords` and `Text.WordTokens`.
    #[serde(rename = "text.lexical")]
    Lexical,
}

/// The model registry (rules 3 and 6).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RegistryConfig {
    /// The longest an idle lazy model holds its memory against a waiting load (it holds twice
    /// its measured load time, at most this); the idle reaper's floor.
    pub min_residency_s: u64,
    /// Model ids that must load in this order (S7's workaround: Parakeet last); empty for none.
    pub load_order: Vec<String>,
}

/// The card and its VRAM budget.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct GpuConfig {
    /// `auto` or a profile name. After loading, the resolved profile name.
    pub profile: String,
    /// VRAM the engine may use: the card minus what other processes hold.
    pub vram_budget_mb: Resolvable<u64>,
    /// Slack for fragmentation and spikes, counted inside the budget.
    pub headroom_mb: Resolvable<u64>,
    /// What another process holds on this card.
    pub reserved_external_mb: Resolvable<u64>,
    /// Size of the device PCM arena; 0 until the `DevicePcm` lane merges.
    pub pcm_arena_mb: u64,
    /// Cubin tier of the card.
    pub kernel_tier: KernelTier,
    /// The card this engine must run on: a PCI bus id, a `GPU-` UUID or a host index; empty
    /// declares none. The engine proves the card it opened by identity and refuses a different
    /// one. Only the shape is checked here; the engine parses it with the GPU crate's matcher.
    pub declared: String,
    /// Cards the engine must never open, named the same way. A host index cannot be proven
    /// inside a container: name those cards by PCI bus id or UUID there.
    pub forbidden: Vec<String>,
    /// Shipped preset layers (`engine/config/classes/`) applied over the profile, in this order:
    /// a VRAM-budget class (`vram-4g`) or the light Whisper model the engine serves in its
    /// Whisper slot (`light-small`, ...). Empty for none.
    pub classes: Vec<String>,
    /// Where the values a profile or class set come from, by key path
    /// (`models.whisper-large-v3-turbo.native.lane.groups`): a profile for a card the project has
    /// not measured, or a class, lists the keys whose value is a derivation nobody measured as
    /// `provisional`. `/healthz` reports them (`profile_values`, `classes`) and the engine logs
    /// one WARN per layer naming them at start. A layer that replaces a key with a measurement
    /// sets it `measured`, with the date and command beside it. Empty for none.
    pub class_sources: BTreeMap<String, ValueSource>,
}

/// Where a configured number comes from.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ValueSource {
    /// Measured on this card, by a command and a row kept beside the value.
    Measured,
    /// A derivation nobody measured.
    Provisional,
}

impl ValueSource {
    /// The name `/healthz` and the configuration use.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Measured => "measured",
            Self::Provisional => "provisional",
        }
    }
}

/// Which kernel artifact crate serves the card.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum KernelTier {
    /// Turing (T4).
    Sm75,
    /// Ampere data centre.
    Sm80,
    /// Ampere consumer and A10G.
    Sm86,
    /// Ada (L4, RTX 40).
    Sm89,
    /// Hopper (H100, H200).
    Sm90,
    /// Consumer Blackwell (RTX 50).
    Sm120,
    /// No GPU.
    #[serde(rename = "none")]
    NoGpu,
}

impl KernelTier {
    /// Every GPU tier, lowest first.
    pub const GPU: [Self; 6] = [
        Self::Sm75,
        Self::Sm80,
        Self::Sm86,
        Self::Sm89,
        Self::Sm90,
        Self::Sm120,
    ];

    /// The name the configuration and `/healthz` use (`sm89`, `none`).
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Sm75 => "sm75",
            Self::Sm80 => "sm80",
            Self::Sm86 => "sm86",
            Self::Sm89 => "sm89",
            Self::Sm90 => "sm90",
            Self::Sm120 => "sm120",
            Self::NoGpu => "none",
        }
    }

    /// The tier whose cubins serve a card of this compute capability, `None` for a capability
    /// no engine image carries cubins for. A cubin runs on later minor revisions of its major
    /// version (NVIDIA's CUDA binary compatibility), so 8.7 takes the 8.6 cubins and 12.1 the
    /// 12.0 ones; a new major version (10.x, 11.x) or a card before Turing has none.
    #[must_use]
    pub const fn from_capability(capability: (u32, u32)) -> Option<Self> {
        match capability {
            (7, 5) => Some(Self::Sm75),
            (8, 0) => Some(Self::Sm80),
            (8, 6 | 7) => Some(Self::Sm86),
            (8, 9) => Some(Self::Sm89),
            (9, 0) => Some(Self::Sm90),
            (12, _) => Some(Self::Sm120),
            _ => None,
        }
    }
}

/// Admission control bounds.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AdmissionConfig {
    /// Audio seconds that may be in flight at once.
    pub max_audio_seconds_in_flight: u64,
    /// Jobs that may wait.
    pub max_queue_size: u32,
    /// Duration charged until the decoder reports the real one.
    pub unknown_duration_s: u64,
    /// Share of capacity kept for the lowest class so it never starves.
    pub backfill_min_share: f64,
    /// How long a job may wait for a model to load.
    pub load_wait_s: u64,
}

/// Capacity of the stage DAG's edges.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PipelineConfig {
    /// One bound per edge.
    pub edges: EdgesConfig,
}

/// Capacity, in items, of each edge.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EdgesConfig {
    /// Fetch to decode.
    pub fetch_decode: u32,
    /// Decode to diarization.
    pub decode_diar: u32,
    /// Diarization to post-processing.
    pub diar_post: u32,
}

/// The decoder child.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DecodeConfig {
    /// Decoder children running at once.
    pub concurrency: Resolvable<u32>,
    /// Size of one read, MiB.
    pub read_chunk_mib: u64,
    /// Time to the first decoded audio before the child is abandoned.
    pub first_audio_timeout_s: u64,
    /// Real-time factor below which the CPU limit stops growing with the duration.
    pub min_rt_factor: f64,
    /// Address-space limit of the child, MiB.
    pub address_space_mib: u64,
    /// The ffmpeg CLI the sandboxed child runs (DR-4).
    pub ffmpeg_path: String,
    /// Largest source copied to scratch for a container that needs seeking, MiB.
    pub input_spool_max_mib: u64,
    /// Hosts a presigned URL may point at; empty refuses URLs.
    pub allowed_hosts: Vec<String>,
    /// Whether a host on the allow-list may resolve to a loopback, private or shared address.
    pub allow_private_networks: bool,
}

/// Directories the engine reads and writes.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ScratchConfig {
    /// Read-only handoff directory shared with the Python workers.
    pub root: String,
    /// Where decoded PCM spools to; the engine's writable volume, which also holds the Parakeet
    /// stage (`parakeet-stage/<id>`). Never under `root`.
    pub spool_dir: String,
    /// Upper bound on the spool, bytes.
    pub spool_max_bytes: u64,
}

/// Listeners and result handling.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ServerConfig {
    /// HTTP listener, `host:port`.
    pub http_bind: String,
    /// gRPC listener, `host:port`.
    pub grpc_bind: String,
    /// Largest gRPC message, bytes.
    pub max_message_bytes: u64,
    /// Size of one streamed result chunk, bytes.
    pub result_chunk_bytes: u64,
    /// How long a finished result is kept.
    pub result_ttl_s: u64,
    /// Finished results kept at most.
    pub result_cache_max: u32,
    /// The parts of the engine this process serves: `["all"]`, or a subset for a deployment
    /// that scales each part as its own service.
    pub roles: Vec<EngineRole>,
}

/// A part of the engine a process can serve on its own.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
pub enum EngineRole {
    /// Every part this build has.
    #[serde(rename = "all")]
    All,
    /// Speaker diarization and voiceprints: `Embed`, diarization jobs.
    #[serde(rename = "diarization")]
    Diarization,
    /// Speech recognition: transcription jobs and `/v1/audio/transcriptions`.
    #[serde(rename = "asr")]
    Asr,
    /// The `Text` service and `/v1/embeddings`; `text.roles` picks its capabilities.
    #[serde(rename = "text")]
    Text,
}

impl EngineRole {
    /// Whether `roles` (a `server.roles` value) serves `self`.
    #[must_use]
    pub fn served_by(self, roles: &[Self]) -> bool {
        roles.iter().any(|r| *r == Self::All || *r == self)
    }
}

/// Internal authentication. Holds a path; the secret itself is never configuration.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AuthConfig {
    /// File holding the shared secret.
    pub internal_secret_file: String,
    /// Whether the compatibility routes need the secret.
    pub compat_routes_require_secret: bool,
}

/// Graceful shutdown.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ShutdownConfig {
    /// Time given to in-flight work; below the compose `stop_grace_period`.
    pub drain_s: u64,
}

/// Metrics and logs.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ObservabilityConfig {
    /// NVML sampling period, ms.
    pub nvml_sample_ms: u64,
    /// Log encoding.
    pub log_format: LogFormat,
}

/// Log encoding.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum LogFormat {
    /// One JSON object per line.
    Json,
    /// Human-readable text.
    Text,
}
