//! The typed engine configuration (plan section 2.4). Every struct rejects unknown keys, so a
//! misspelt key fails at start instead of being ignored. There are no serde defaults: a missing
//! key is an error, and `config/defaults.toml` is the one place that documents every field.

use serde::{Deserialize, Serialize};

use crate::resolvable::Resolvable;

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
    /// Live sessions (Wave 4).
    pub live: LiveConfig,
}

/// `POST /v1/audio/transcriptions` (the OpenAI-compatible facade).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct OpenAiConfig {
    /// Where an uploaded file is spooled while its job runs.
    pub upload_dir: String,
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

/// Live sessions (Wave 4 plan sections 3.9 and 4.3). Infrastructure only: the user-facing
/// switches are DB-backed settings on the API side. A slot count of 0 serves no live session
/// on that engine kind; with every count 0 the `/v1/live` route is not mounted.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LiveConfig {
    /// This engine's routable name, the `eng` claim of the tokens minted for it and the
    /// `<engine>` of the `/engine/<engine>/v1/live` proxy path.
    pub engine_name: String,
    /// Sequence slots of the NVIDIA streaming model.
    pub max_streams: u32,
    /// Device memory one live session holds (its streaming state), MiB. Each admitted session
    /// leases this from the VRAM governor; about 15 MiB per stream at FP16 (scriptrs, Wave 4
    /// prior-art plan S10).
    pub stream_vram_mb: u64,
    /// Sequence slots of the re-decode engines.
    pub max_redecode_sessions: RedecodeSessions,
    /// No audio from the socket for this long ends the session `idle` and frees its slot.
    pub max_session_idle_ms: u64,
    /// Seconds of audio each session's PCM ring holds.
    pub ring_s: u32,
    /// `Origin` values allowed to open a live socket (exact match).
    pub allowed_origins: Vec<String>,
    /// Directory of the API's Ed25519 public keys, one `<kid>.pub.pem` each.
    pub keys_dir: String,
    /// The API's internal `LiveControl` endpoint.
    pub control_url: String,
    /// Redis for single-use token ids and the `live_control` channel (no credentials here).
    pub redis_url: String,
    /// File holding the Redis password; empty for none.
    pub redis_password_file: String,
    /// Where each session's audio is archived.
    pub archive: LiveArchiveConfig,
    /// The re-decode engines' window and commit constants.
    pub redecode: LiveRedecodeConfig,
    /// Speech start and end, and when an utterance is over.
    pub endpoint: LiveEndpointConfig,
    /// The bounds of the live voiceprint matcher.
    pub voiceprint: LiveVoiceprintConfig,
    /// Online diarization of live sessions.
    pub diar: LiveDiarConfig,
}

/// Online diarization of live sessions (L4-C): diart's method on the loaded speakrs models
/// (docs/design/v080_live_prior_art_plan.md section 2.5). The window is the segmentation model's
/// own (10 s for segmentation-3.0), not a key. The thresholds start at diart's AMI row (plan
/// C-6) and are re-tuned on AMI dev, never on test.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LiveDiarConfig {
    /// Wall time between two ticks, ms.
    pub tick_ms: u32,
    /// Audio between two windows of a session, ms (diart `step`).
    pub step_ms: u32,
    /// How far behind a window's end the region it answers for lies, ms (diart `latency`).
    pub latency_ms: u32,
    /// Peak activation that makes a local speaker active (diart `tau_active`).
    pub tau_active: f64,
    /// Mean activation over a window that lets a speaker create or update a centre (diart
    /// `rho_update`).
    pub rho_update: f64,
    /// Cosine distance at or past which a speaker is not matched to a centre (diart
    /// `delta_new`).
    pub delta_new: f64,
    /// A cap on speakers per session; 0 is no cap (the default: any number of speakers).
    pub max_speakers: u32,
    /// Windows one session may run in one tick when it fell behind.
    pub max_windows_per_tick: u32,
    /// Bound on each of a tick's two model calls, ms; a call past it is cancelled and the
    /// windows are tried again next tick.
    pub call_deadline_ms: u32,
}

/// The bounds of the live voiceprint matcher (L4-G1): the host indexes it holds, and how its
/// calls to the API are bounded and retried. Defaults equal the matcher's coded ones
/// (`VoiceprintSettings::new`; a server test holds them equal).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LiveVoiceprintConfig {
    /// Memory all held indexes may use together, MiB; least recently used ones without a session
    /// are evicted past it.
    pub index_memory_mb: u64,
    /// Indexes held at once (one per owner scope with a session or recently used).
    pub max_indexes: u32,
    /// Deletions the delete log remembers while an index loads.
    pub delete_log: u32,
    /// Profiles one index may hold; a larger scope runs without voiceprints.
    pub max_profiles_per_index: u32,
    /// Every index with a session is re-validated this often, s (pub/sub is at most once).
    pub revalidate_s: u64,
    /// Longest wait for the next chunk of a centroid stream, ms.
    pub chunk_timeout_ms: u64,
    /// `ValidateIndexVersion` and a one-profile fetch.
    pub call: LiveRetryConfig,
    /// A whole-scope load.
    pub load: LiveRetryConfig,
}

/// Bound and retries of one kind of call to the API.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LiveRetryConfig {
    /// Bound on each attempt, ms.
    pub timeout_ms: u64,
    /// Attempts in total.
    pub attempts: u32,
    /// Wait before the second attempt, ms; doubled for each later one.
    pub backoff_ms: u64,
}

/// How words of two consecutive re-decodes are compared by the commit rule.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum LiveCompare {
    /// Byte for byte, as the reference does.
    Exact,
    /// Case and surrounding punctuation ignored.
    Folded,
}

/// The re-decode engines (Parakeet, Whisper): LocalAgreement-2 over a re-decoded window
/// (whisper_streaming, arXiv:2307.14743). The defaults are the reference's, except where a
/// comment says otherwise.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LiveRedecodeConfig {
    /// New audio between two windows of a session, ms (the reference's `min-chunk-size`, 1 s).
    pub hop_ms: u32,
    /// Audio before the voice activity's speech start that a window includes, seconds.
    pub preroll_s: f64,
    /// The audio buffer is trimmed at a segment end once it is longer than this, seconds (the
    /// reference's `buffer_trimming_sec`).
    pub trim_buffer_s: f64,
    /// The prompt is the newest committed text before the buffer, up to this many characters (the
    /// reference counts characters, not words). Only Whisper takes one.
    pub prompt_chars: u32,
    /// How committed words are compared.
    pub compare: LiveCompare,
    /// A session that asks for `auto` locks the language its first window identified only once
    /// the window holds this many seconds of speech; earlier windows are identified again. No
    /// reference gives a figure (Whisper itself identifies on the first 30 s, whisper_streaming
    /// takes the language as an argument); the value is a floor under the 2-3 s below which an
    /// identification is not trusted, and the T6 measurement sets it.
    pub language_lock_voiced_s: f64,
    /// A window's job is failed, and its decoder stops waiting, this long after it was queued,
    /// ms. A newer window replaces a late partial; this only bounds a stuck model call.
    pub window_deadline_ms: u64,
}

/// The shared endpointer (Silero's `VADIterator` and sherpa-onnx's three endpoint rules).
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LiveEndpointConfig {
    /// Probabilities at or above this start speech (Silero: 0.5).
    pub threshold: f64,
    /// While in speech, probabilities below this count as silence (Silero: `threshold - 0.15`).
    pub neg_threshold: f64,
    /// Padding put before a speech start and after an end, ms (Silero: 30).
    pub speech_pad_ms: u32,
    /// Rule 1: trailing silence that ends an utterance even if nothing was decoded, s (2.4).
    pub rule1_silence_s: f64,
    /// Rule 3: the longest an utterance may grow, s (sherpa-onnx: 20).
    pub rule3_max_utterance_s: f64,
    /// Audio kept before a speech start while outside speech, s (whisper_streaming: 1).
    pub preroll_s: f64,
    /// What differs for the re-decode engines.
    pub redecode: LiveEndpointRedecode,
}

/// The silence lengths of the re-decode engines (Wave 4 prior-art plan, V-2: 600 ms).
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LiveEndpointRedecode {
    /// Silence that ends speech, ms.
    pub min_silence_ms: u32,
    /// Rule 2: trailing silence that ends an utterance after something was decoded, s.
    pub rule2_silence_s: f64,
}

/// The S3-compatible store sessions' audio is archived in (`live/<file_uuid>/audio.wav`). With
/// an empty `endpoint` there is no archive: sessions run, `SessionEnded` reports no archive and
/// the browser's backup is the only copy.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LiveArchiveConfig {
    /// Endpoint URL, for example the MinIO service; empty turns the archive off.
    pub endpoint: String,
    /// Bucket name.
    pub bucket: String,
    /// Region; MinIO accepts any value.
    pub region: String,
    /// File holding the access key id.
    pub access_key_file: String,
    /// File holding the secret access key.
    pub secret_key_file: String,
    /// Plain `http` endpoints (the in-network MinIO) need this.
    pub allow_http: bool,
    /// Timeout of one request, seconds.
    pub request_timeout_s: u64,
    /// Retries `object_store` makes before it gives up.
    pub max_retries: u32,
}

impl LiveArchiveConfig {
    /// Whether an archive store is configured.
    #[must_use]
    pub const fn enabled(&self) -> bool {
        !self.endpoint.is_empty()
    }
}

impl LiveConfig {
    /// Whether any live slot is configured.
    #[must_use]
    pub const fn enabled(&self) -> bool {
        self.max_streams > 0
            || self.max_redecode_sessions.parakeet > 0
            || self.max_redecode_sessions.whisper > 0
    }
}

/// Sequence slots per re-decode engine.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RedecodeSessions {
    /// Parakeet re-decode sessions.
    pub parakeet: u32,
    /// Whisper re-decode sessions.
    pub whisper: u32,
}

/// The Silero VAD the ASR stage runs on the CPU (`ot-engine-vad`, native Rust).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct VadConfig {
    /// faster-whisper 1.2.1's `silero_vad_v6.onnx`, checked by sha256 when it loads.
    pub model: String,
}

/// Language-ID routing (wave-2 plan section 12): Parakeet runs only for a language it has, so a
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

/// The `Text` service (full-pipeline plan sections 3.4 and 10.1).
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
    /// Threads of the CPU pool spaCy and the PII analyzer run on.
    pub cpu_threads: u32,
}

/// Where the `Text` encoders run.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum TextDevice {
    /// The card the process sees as ordinal 0, FP16 weights on the engine's kernels.
    #[serde(rename = "cuda")]
    Cuda,
    /// The host, FP32 weights.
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
}

/// The model registry (wave-2 plan section 3.2, rules 3 and 6).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RegistryConfig {
    /// Seconds a lazy model stays on the card after its last use before it may be evicted.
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
    /// Ada (L4).
    Sm89,
    /// Blackwell.
    Sm120,
    /// No GPU.
    #[serde(rename = "none")]
    NoGpu,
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
    /// Read-ahead of a source, MiB.
    pub read_ahead_mib: u64,
    /// Size of one read, MiB.
    pub read_chunk_mib: u64,
    /// Time to the first decoded audio before the child is abandoned.
    pub first_audio_timeout_s: u64,
    /// Real-time factor below which the CPU limit stops growing with the duration.
    pub min_rt_factor: f64,
    /// Address-space limit of the child, MiB.
    pub address_space_mib: u64,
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
    /// Where decoded PCM spools to.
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
    /// Speaker diarization and voiceprints: `/diarize`, `/embed_window`, `Embed`, diarization jobs.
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
    /// Whisper large-v3-turbo (the default Whisper model).
    #[serde(rename = "whisper-large-v3-turbo")]
    pub whisper_large_v3_turbo: WhisperModelConfig,
    /// Parakeet TDT 0.6B v3 (the default Parakeet model, 25 European languages).
    #[serde(rename = "parakeet-tdt-0_6b-v3")]
    pub parakeet_tdt_0_6b_v3: ParakeetModelConfig,
    /// Parakeet TDT 0.6B v2 (English only), served when it is named.
    #[serde(rename = "parakeet-tdt-0_6b-v2")]
    pub parakeet_tdt_0_6b_v2: ParakeetModelConfig,
}

impl ModelsConfig {
    /// Every model table, with its id: the registry's view of the config.
    #[must_use]
    pub fn placements(&self) -> [(&'static str, Residency, &VramLease); 4] {
        [
            (
                "speakrs-community1",
                self.speakrs_community1.residency,
                &self.speakrs_community1.vram,
            ),
            (
                "whisper-large-v3-turbo",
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
        ]
    }
}

/// The runtime that serves an ASR model (`models.<id>.backend`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum AsrRuntime {
    /// CTranslate2 through the bridge (Whisper, Wave 2).
    Ct2,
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
    /// The runtime that serves it: `native` (track WN) or `ct2` (the CTranslate2 bridge,
    /// which this engine does not build).
    pub backend: AsrRuntime,
    /// VRAM this model holds.
    pub vram: VramLease,
    /// The model's dynamic batcher (the windows of every job queue here).
    pub batching: BatchingConfig,
    /// The native runtime (`backend = "native"`).
    pub native: NativeWhisperConfig,
}

/// The native Whisper runtime of a model (WN plan section 5.11): where its exported weights
/// are and the decode lane's geometry.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct NativeWhisperConfig {
    /// The exported model (`ot-engine models export-whisper`): `manifest.json`,
    /// `weights.safetensors` and `tokenizer.json`.
    pub dir: String,
    /// Where the model runs.
    pub device: NativeDevice,
    /// The models volume the tuned GEMM algorithms persist under (`<volume>/engine/tune/`);
    /// empty takes cuBLASLt's first heuristic at every start and stores nothing.
    pub tune_volume: String,
    /// Decode steps launched as captured CUDA graphs.
    pub graphs: bool,
    /// Decode steps between two host checks of the lane.
    pub steps_per_check: u32,
    /// The decode lane.
    pub lane: NativeLaneConfig,
}

/// Where a native Whisper model runs.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum NativeDevice {
    /// The CUDA lane on the engine's card (FP16 weights, the GPU baseline's arithmetic).
    Cuda,
    /// The FP32 host reference: exact and slow, for checks on a machine without a card.
    Cpu,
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
/// recording is cut into slices (wave-2 plan section 10.3).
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
    /// Largest batch while a live session is open (the gate L4-A sets).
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
