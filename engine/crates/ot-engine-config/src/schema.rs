//! The typed engine configuration. Every struct rejects unknown keys, so a
//! misspelt key fails at start instead of being ignored. There are no serde defaults: a missing
//! key is an error, and `config/defaults.toml` is the one place that documents every field.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

use crate::resolvable::Resolvable;

pub use crate::fleet_schema::*;
pub use crate::live_schema::*;
pub use crate::mirror_schema::*;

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

/// The Silero VAD the ASR stage runs on the CPU (`ot-engine-vad`, native Rust).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct VadConfig {
    /// faster-whisper 1.2.1's `silero_vad_v6.onnx`, checked by sha256 when it loads.
    pub model: String,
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

/// Per-model tables. A model id is a field, so a misspelt id is an unknown key.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ModelsConfig {
    /// The speakrs diarization and embedding models.
    #[serde(rename = "speakrs-community1")]
    pub speakrs_community1: SpeakrsConfig,
    /// The speaker gender classifier (model set `gender`), run where speakrs runs.
    pub gender: GenderModelConfig,
    /// The word aligners (model sets `align-<language>`), run where Whisper runs.
    pub align: AlignModelsConfig,
    /// Whisper large-v3-turbo (the default Whisper model).
    #[serde(rename = "whisper-large-v3-turbo")]
    pub whisper_large_v3_turbo: WhisperModelConfig,
    /// Parakeet TDT 0.6B v3 (the default Parakeet model, 25 European languages).
    #[serde(rename = "parakeet-tdt-0_6b-v3")]
    pub parakeet_tdt_0_6b_v3: ParakeetModelConfig,
    /// Parakeet TDT 0.6B v2 (English only), served when it is named.
    #[serde(rename = "parakeet-tdt-0_6b-v2")]
    pub parakeet_tdt_0_6b_v2: ParakeetModelConfig,
    /// Parakeet TDT-CTC 110M (English only, the light Parakeet), served on its TDT head when this
    /// table is present. Absent by default: the table, the model's catalog row and its model set
    /// wait for the light-model measurement (S9), and an operator who provisioned the set
    /// (`OT_ENGINE_OPTIONAL_SETS=parakeet-tdt-ctc-110m`) adds the table to serve it.
    #[serde(
        default,
        rename = "parakeet-tdt-ctc-110m",
        skip_serializing_if = "Option::is_none"
    )]
    pub parakeet_tdt_ctc_110m: Option<ParakeetModelConfig>,
}

impl ModelsConfig {
    /// Every model table, with the id the registry knows the model by (the Whisper slot's is the
    /// model it serves, `native.model`): the registry's view of the config.
    #[must_use]
    pub fn placements(&self) -> Vec<(&str, Residency, &VramLease)> {
        let light = self
            .parakeet_tdt_ctc_110m
            .as_ref()
            .map(|m| ("parakeet-tdt-ctc-110m", m.residency, &m.vram));
        let mut all = vec![
            (
                "speakrs-community1",
                self.speakrs_community1.residency,
                &self.speakrs_community1.vram,
            ),
            (
                self.whisper_large_v3_turbo.native.model.as_str(),
                self.whisper_large_v3_turbo.residency,
                &self.whisper_large_v3_turbo.vram,
            ),
            (
                "parakeet-tdt-0_6b-v3",
                self.parakeet_tdt_0_6b_v3.residency,
                &self.parakeet_tdt_0_6b_v3.vram,
            ),
            (
                "parakeet-tdt-0_6b-v2",
                self.parakeet_tdt_0_6b_v2.residency,
                &self.parakeet_tdt_0_6b_v2.vram,
            ),
        ];
        all.extend(light);
        all
    }
}

/// The runtime that serves an ASR model (`models.<id>.backend`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum AsrRuntime {
    /// The native Whisper runtime (track WN).
    Native,
    /// scriptrs (Parakeet).
    Scriptrs,
}

/// An ASR model table: placement and the VRAM the governor leases for it. The adapter lanes add
/// their runtime-specific sub-tables.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AsrModelConfig {
    /// Pinned or lazy.
    pub residency: Residency,
    /// The runtime that serves it.
    pub backend: AsrRuntime,
    /// VRAM this model holds.
    pub vram: VramLease,
    /// The model's dynamic batcher.
    pub batching: BatchingConfig,
}

/// A Whisper model table: what every ASR model has, and the native runtime's own sub-table.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct WhisperModelConfig {
    /// Pinned or lazy.
    pub residency: Residency,
    /// The runtime that serves it: `native`, the engine's own Whisper runtime.
    pub backend: AsrRuntime,
    /// VRAM this model holds.
    pub vram: VramLease,
    /// The model's dynamic batcher (the windows of every job queue here).
    pub batching: BatchingConfig,
    /// The native runtime (`backend = "native"`).
    pub native: NativeWhisperConfig,
}

/// The native Whisper runtime of a model: where its exported weights
/// are and the decode lane's geometry.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct NativeWhisperConfig {
    /// The engine id of the Whisper model the slot serves, as the model descriptors name it
    /// (`whisper-large-v3-turbo`, `whisper-tiny`, ...). The slot's table keeps its name whatever
    /// the model; the id is what provenance, `/healthz`, the metrics label and the registry use.
    pub model: String,
    /// The exported model (`ot-engine models export-whisper`): `manifest.json`,
    /// `weights.safetensors` and `tokenizer.json`.
    pub dir: String,
    /// Where the model runs.
    pub device: NativeDevice,
    /// The storage of the exported weights `dir` holds: FP16, or the INT8 encoder products.
    pub weights: NativeWeights,
    /// The volume the tuned GEMM algorithms persist under (`<volume>/engine/tune/`); it must be
    /// writable by the engine and survive a restart (`scratch.spool_dir`'s volume by default).
    /// Empty takes cuBLASLt's first heuristic at every start and stores nothing.
    pub tune_volume: String,
    /// Decode steps launched as captured CUDA graphs.
    pub graphs: bool,
    /// Decode steps between two host checks of the lane.
    pub steps_per_check: u32,
    /// The decode lane.
    pub lane: NativeLaneConfig,
    /// The other Whisper models this engine serves when a job names one, by engine id, each with
    /// its exported model's directory (as `dir`). On the card each is a lazy model of the card's
    /// registry: loaded with this slot's lane, device and batching when a job first names it,
    /// evicted when idle or when another model needs the room, refused with `device_bytes` when
    /// it cannot fit the budget. An entry whose export is missing is skipped and `/healthz` says
    /// why; the slot's own model is skipped. Not served on the CPU, which runs the slot's model.
    #[serde(default)]
    pub on_demand: BTreeMap<String, String>,
}

/// Where a native Whisper model runs.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum NativeDevice {
    /// The CUDA lane on the engine's card (FP16 weights, the GPU baseline's arithmetic).
    Cuda,
    /// The native CPU backend on the `[cpu]` budget's threads: hosts without a
    /// card and the CPU-only image.
    Cpu,
}

/// The weights of a native Whisper model on the CUDA lane.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum NativeWeights {
    /// Every tensor FP16 (the GPU baseline's arithmetic).
    F16,
    /// The encoder's linear layers W8A8 (INT8 weights with a scale per output row, activations
    /// quantized per row on the fly, INT32 products), everything else FP16. CUDA only: the host
    /// reference is FP32.
    I8,
}

/// The decode lane: `groups` windows decode at once, each on `width` rows.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct NativeLaneConfig {
    /// Windows in the lane at once.
    pub groups: u32,
    /// Rows per window: the widest beam a request may ask for.
    pub width: u32,
}

/// A Parakeet model table: what every ASR model has, scriptrs' own scheduler and the way a
/// recording is cut into slices.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ParakeetModelConfig {
    /// Pinned or lazy.
    pub residency: Residency,
    /// The runtime that serves it: `scriptrs`.
    pub backend: AsrRuntime,
    /// VRAM this model holds.
    pub vram: VramLease,
    /// scriptrs' scheduler batches the model's 30 s windows; `max_batch` and
    /// `max_queue_delay_us` are its `max_batch` and `batch_wait`.
    pub batching: BatchingConfig,
    /// scriptrs' scheduler and the files it loads.
    pub scriptrs: ScriptrsConfig,
    /// The slice planner and the in-flight bounds.
    pub slices: SlicesConfig,
}

/// scriptrs' `SchedulerConfig` and its model files (`models.<id>.scriptrs`).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ScriptrsConfig {
    /// The pinned model directory: `<models root>/<set dir>/<revision>`.
    pub dir: String,
    /// Windows the decoder works on at once; at least `batching.max_batch`.
    pub decoder_rows: u32,
    /// Mel frames one full encoder batch covers.
    pub frames_per_batch: u32,
    /// Fewest windows an encoder batch grows to.
    pub min_batch: u32,
    /// Threads that compute window features ahead of the model.
    pub feature_workers: u32,
    /// Unfinished slices the scheduler holds at once.
    pub max_requests: u32,
    /// Device memory each of scriptrs' two shape caches may hold, MB (U1's `CacheBudget`).
    pub cache_budget_mb: u32,
    /// The most 30 s windows of batch slices one encoder launch holds while a live session is
    /// open (U20's backlog cap); no cap while none is.
    pub live_open_launch_windows: u32,
}

/// How a recording becomes slices, and how many are in flight (`models.<id>.slices`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SlicesConfig {
    /// The length a cut prefers, seconds.
    pub target_s: u32,
    /// The earliest a cut may fall, seconds after the slice start.
    pub min_s: u32,
    /// The longest a slice may be, seconds (its host `f32` is `max_s` * 64 kB).
    pub max_s: u32,
    /// The shortest pause a cut may fall in, ms.
    pub min_cut_silence_ms: u32,
    /// Pauses longer than this are not submitted when the request's VAD is on, seconds.
    pub skip_silence_s: u32,
    /// Slices of one job queued or on the device at once.
    pub in_flight_per_job: u32,
    /// Slices on the device at once, over all jobs.
    pub max_in_flight: u32,
}

/// A per-model dynamic batcher, with Triton's semantics (`docs/user_guide/batcher.md`).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BatchingConfig {
    /// Batch sizes sent as soon as they can be formed, ascending; empty for none.
    pub preferred_batch_sizes: Resolvable<Vec<u32>>,
    /// Largest batch.
    pub max_batch: Resolvable<u32>,
    /// How long the oldest item may wait for a preferred batch, microseconds.
    pub max_queue_delay_us: Resolvable<u32>,
    /// Items each class may queue before a submission is refused.
    pub max_queue_size: u32,
    /// Largest batch while a live session is open (set by the live-open cap).
    pub live_open_max_batch: u32,
}

/// Placement of a model.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Residency {
    /// Loaded at start and never evicted.
    Pinned,
    /// Loaded on first use and evictable.
    Lazy,
}

/// speakrs execution mode.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum SpeakrsMode {
    /// CUDA.
    #[serde(rename = "cuda")]
    Cuda,
    /// CUDA with the fast path.
    #[serde(rename = "cuda-fast")]
    CudaFast,
    /// CPU.
    #[serde(rename = "cpu")]
    Cpu,
}

/// Matrix-multiply precision.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum MathMode {
    /// Full fp32.
    Fp32,
    /// TensorFloat-32.
    Tf32,
}

/// How an embedding window is cut.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum WindowRule {
    /// Tile short audio to 10 s.
    #[serde(rename = "tile_to_10s")]
    TileTo10s,
    /// Keep the native length.
    NativeLength,
}

/// The speakrs model table.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SpeakrsConfig {
    /// Pinned or lazy.
    pub residency: Residency,
    /// Directory of the model files.
    pub dir: String,
    /// Execution mode.
    pub mode: SpeakrsMode,
    /// Segmentation precision.
    pub segmentation_math: MathMode,
    /// Embedding precision.
    pub embedding_math: Resolvable<MathMode>,
    /// Whether CUDA graphs are captured.
    pub graphs: bool,
    /// speakrs tune file.
    pub tune_file: String,
    /// VRAM this model holds.
    pub vram: VramLease,
    /// Diarization batching.
    pub diar: DiarBatching,
    /// Embedding batching.
    pub embed: EmbedBatching,
}

/// The speaker gender classifier (`models.gender`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct GenderModelConfig {
    /// Directory of the model set: `<models root>/gender/<revision>`. Gender is served only once
    /// `ot-engine models verify --set gender` has verified the set there.
    pub dir: String,
    /// Longest clip of one speaker window the model sees, seconds (2 to 20).
    pub max_clip_seconds: f64,
}

/// The word aligners (`models.align`): wav2vec2 CTC models that re-time Whisper's words when a
/// job asks for it. One table per language with a
/// pinned set, so a misspelt language is an unknown key.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AlignModelsConfig {
    /// Longest chunk of audio one alignment pass sees, seconds (1 to 20, the encoder's limit):
    /// a segment longer than this is cut between words.
    pub max_chunk_seconds: f64,
    /// English: `facebook/wav2vec2-base-960h` (model set `align-en`).
    pub en: AlignModelConfig,
}

/// One language's aligner (`models.align.<language>`).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AlignModelConfig {
    /// Directory of the model set: `<models root>/align-<language>/<revision>`. The language is
    /// served only once `ot-engine models verify --set align-<language>` has verified it there.
    pub dir: String,
}

/// VRAM a pinned model holds; summed by the budget check.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct VramLease {
    /// Weights, MB.
    pub weights_mb: Resolvable<u64>,
    /// Workspace and activations, MB.
    pub workspace_mb: Resolvable<u64>,
}

/// Diarization batching.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DiarBatching {
    /// Files processed as one unit.
    pub max_files_per_unit: Resolvable<u32>,
    /// How long a unit waits to fill, microseconds.
    pub max_queue_delay_us: Resolvable<u32>,
    /// Queue capacity.
    pub queue_size: u32,
}

/// Embedding batching.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EmbedBatching {
    /// Window rule.
    pub window_rule: Resolvable<WindowRule>,
    /// Windows in one unit.
    pub max_windows_per_unit: Resolvable<u32>,
    /// Windows in one request.
    pub max_windows_per_request: u32,
    /// How long a unit waits to fill, microseconds.
    pub max_queue_delay_us: Resolvable<u32>,
    /// Queue capacity.
    pub queue_size: u32,
}
