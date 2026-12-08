//! The `[live]` tables of the engine configuration (Wave 4 plan sections 3.9 and 4.3): live
//! sessions' slots, online diarization, voiceprint matching, re-decode, endpointing and the
//! audio archive. Same rules as the rest of the schema: every struct rejects unknown keys and
//! has no serde defaults.

use serde::{Deserialize, Serialize};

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
    /// The NVIDIA streaming model and how it is loaded.
    pub streaming: LiveStreamingConfig,
    /// Device memory one live session holds (its streaming state), MiB. Each admitted session
    /// leases this from the VRAM governor; about 15 MiB per stream at FP16 (scriptrs, Wave 4
    /// prior-art plan S10).
    pub stream_vram_mb: u64,
    /// Sequence slots of the re-decode engines.
    pub max_redecode_sessions: RedecodeSessions,
    /// Whether the slot counts were measured on this card or are a derivation.
    pub capacity_source: CapacitySource,
    /// No audio from the socket for this long ends the session `idle` and frees its slot.
    pub max_session_idle_ms: u64,
    /// Seconds of audio each session's PCM ring holds.
    pub ring_s: u32,
    /// `Origin` values allowed to open a live socket besides the page's own, lower-cased and
    /// without a trailing `/`. Read from a list or from the API's `CORS_ORIGINS` text
    /// (comma-separated or a JSON list, quoted or not), which the shipped compose passes.
    #[serde(deserialize_with = "origins")]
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

/// The model set the NVIDIA streaming engine serves (`live.streaming.set`), named as in
/// `engine/models/manifest.toml`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum LiveStreamingSet {
    /// Nemotron Speech Streaming EN 0.6B: English.
    #[serde(rename = "nemotron-speech-streaming-en-0_6b")]
    NemotronEn,
    /// Nemotron 3.5 ASR Streaming 0.6B: 40 language-locales, or `auto`, by language prompt.
    #[serde(rename = "nemotron-3_5-asr-streaming-0_6b")]
    Nemotron35,
}

impl LiveStreamingSet {
    /// Every set the engine can serve.
    pub const ALL: [Self; 2] = [Self::NemotronEn, Self::Nemotron35];

    /// The set's name in the model manifest.
    #[must_use]
    pub const fn name(self) -> &'static str {
        match self {
            Self::NemotronEn => "nemotron-speech-streaming-en-0_6b",
            Self::Nemotron35 => "nemotron-3_5-asr-streaming-0_6b",
        }
    }

    /// Encoder frames of lookahead (80 ms each) the model was trained with, the only ones it runs
    /// at (scriptrs `StreamingConfig::lookahead`): 0, 1, 6 or 13 for Nemotron Speech Streaming EN
    /// (chunks of 80, 160, 560 or 1120 ms), 0, 3, 6 or 13 for Nemotron 3.5 ASR Streaming (80, 320,
    /// 560 or 1120 ms). `ot-engine-live`'s `protocol::STREAMING_LOOKAHEADS` is every set's
    /// together; a server test holds the two equal.
    #[must_use]
    pub const fn lookaheads(self) -> &'static [u32] {
        match self {
            Self::NemotronEn => &[0, 1, 6, 13],
            Self::Nemotron35 => &[0, 3, 6, 13],
        }
    }
}

/// Encoder GEMM precision of the NVIDIA streaming model (scriptrs `Precision`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum LiveStreamingPrecision {
    /// FP16 GEMMs: 1.4 to 1.9 times as fast as FP32, WER within 0.003 points of it (scriptrs).
    Fp16,
    /// FP32 GEMMs: NeMo's streaming tokens exactly.
    Fp32,
}

/// The NVIDIA streaming model (FU-09): scriptrs' `StreamingModel` over the converted set at `dir`.
/// Docs: <https://docs.rs/scriptrs/0.5.1/scriptrs/struct.StreamingConfig.html>.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LiveStreamingConfig {
    /// The model set served.
    pub set: LiveStreamingSet,
    /// The converted set's directory: `<models root>/<set dir>/<revision>`.
    pub dir: String,
    /// Encoder frames of lookahead a session gets when its `start` names none; one of the set's
    /// [`LiveStreamingSet::lookaheads`].
    pub lookahead: u32,
    /// Encoder GEMM precision.
    pub precision: LiveStreamingPrecision,
    /// Most chunks encoded together in one batch (scriptrs `max_batch`).
    pub max_batch: u32,
    /// Device memory the weights are leased for while the model is loaded, MiB.
    pub weights_mb: u64,
}

/// `live.allowed_origins` as a list, or as the text the API's `CORS_ORIGINS` holds: an empty value
/// (unset), one origin, a comma-separated list, or a JSON list, the last also after a shell has
/// stripped its quotes (`opentr.sh` sources `.env`). Each origin is compared the way the API's
/// `/api/ws` check compares it: case-insensitively, a trailing `/` ignored.
fn origins<'de, D: serde::Deserializer<'de>>(d: D) -> Result<Vec<String>, D::Error> {
    #[derive(Deserialize)]
    #[serde(untagged)]
    enum Form {
        List(Vec<String>),
        Text(String),
    }
    let items = match Form::deserialize(d)? {
        Form::List(list) => list,
        Form::Text(text) => {
            let inner = text.trim();
            let inner = inner
                .strip_prefix('[')
                .and_then(|i| i.strip_suffix(']'))
                .unwrap_or(inner);
            inner.split(',').map(str::to_owned).collect()
        }
    };
    Ok(items
        .iter()
        .map(|o| {
            o.trim()
                .trim_matches(|c| c == '"' || c == '\'')
                .trim_end_matches('/')
                .to_ascii_lowercase()
        })
        .filter(|o| !o.is_empty())
        .collect())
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

/// The S3-compatible store sessions' audio is archived in, as segment objects
/// `live-parts/<file_uuid>/<first_sample>.s16le` the API assembles into `live/<file_uuid>/audio.wav`. With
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
    /// Seconds of audio in one segment object (`live-parts/<file_uuid>/<first_sample>.s16le`).
    pub segment_s: u32,
    /// Seconds of audio the uploader holds while the store is slow; past it the oldest is dropped.
    pub max_pending_s: u32,
    /// Further tries of a segment that still fails after `object_store`'s retries, before it
    /// becomes a hole.
    pub segment_retries: u32,
    /// Seconds of pending audio past which the user is told saving is delayed.
    pub delayed_after_s: u32,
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

/// Where the live slot counts come from.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum CapacitySource {
    /// `ot-engine-bench live-capacity` kept them within the latency bounds on this card.
    Measured,
    /// A derivation nobody measured on this card.
    Provisional,
}

impl CapacitySource {
    /// The name `/healthz` and the configuration use.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Measured => "measured",
            Self::Provisional => "provisional",
        }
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
