//! The `[live]` tables of the engine configuration: live
//! sessions' slots, online diarization, voiceprint matching, re-decode, endpointing and the
//! audio archive. Same rules as the rest of the schema: every struct rejects unknown keys and
//! has no serde defaults.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

use crate::models_schema::Residency;

/// Live sessions. Infrastructure only: the user-facing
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
    /// leases this from the VRAM governor; about 15 MiB per stream at FP16 (scriptrs).
    pub stream_vram_mb: u64,
    /// Live sessions whose `stream_vram_mb` the governor holds for live at all times, so that
    /// many are admitted whatever batch work leases. Unset: `max_streams`. At most the slot
    /// count; read it through [`LiveConfig::reserved_sessions`].
    #[serde(default)]
    pub reserved_streams: Option<u32>,
    /// How long a session beyond the reserve, on a full card, waits for a batch unit to give its
    /// memory back (after idle models were evicted and batch caps halved) before it is refused
    /// `busy` (vram).
    pub yield_wait_ms: u64,
    /// Sequence slots of the re-decode engines.
    pub max_redecode_sessions: RedecodeSessions,
    /// Whether the slot counts were measured on this card or are a derivation.
    pub capacity_source: CapacitySource,
    /// How batch work yields to open live sessions.
    pub control: LiveControl,
    /// The control loop's window, steps and latency budgets, read when `control = "aimd"`.
    pub aimd: LiveAimdConfig,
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
    /// Nemotron 3.5 ASR Streaming 0.6B: the 32 language-locales its card calls ready, or `auto`,
    /// by language prompt.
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

    /// The constant bias of the set's word times at `lookahead`, ms, added to every word's start
    /// and end (the batch descriptors' `timing_offset_ms`). Measured 2026-12-08 on an RTX A6000 at
    /// the default lookahead 6 and FP16, one session per meeting over AMI dev (18 meetings,
    /// 9.67 h), scored with `scripts/bench/score_asr_parity.py`: English words start +0.29 s late
    /// (signed median, n 74,919), Nemotron 3.5 words +0.35 s (`en-US`, n 70,294). The bias grows
    /// with the chunk, so the other lookaheads, not measured, are not shifted (0).
    #[must_use]
    pub const fn timing_offset_ms(self, lookahead: u32) -> i32 {
        match (self, lookahead) {
            (Self::NemotronEn, 6) => -290,
            (Self::Nemotron35, 6) => -350,
            _ => 0,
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

/// The NVIDIA streaming model: scriptrs' `StreamingModel` over the converted set at `dir`.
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
    /// `pinned`: the default lookahead's model loads at start and is never evicted, so a session
    /// opens without waiting for the load; its `weights_mb` is committed against the card's
    /// budget. `lazy`: loaded on the first session, given back when idle. Other lookaheads are
    /// always lazy.
    pub residency: Residency,
    /// How long a complete chunk waits for other sessions' chunks to join its `process` call,
    /// ms; 0 processes every chunk as soon as it is complete.
    pub batch_window_ms: u32,
    /// How long one round of the streaming thread (feed, `process`, answer) may run before the
    /// sessions it holds up are sent `degraded`, ms.
    pub tick_deadline_ms: u32,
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

/// Online diarization of live sessions: diart's method on the loaded speakrs models.
/// The window is the segmentation model's own (10 s for segmentation-3.0), not a key. The
/// thresholds start at diart's AMI row and are re-tuned on AMI dev, never on test.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LiveDiarConfig {
    /// Wall time between two ticks, ms.
    pub tick_ms: u32,
    /// VRAM the live diarizer's own copy of the speakrs models leases beyond their weights, MB.
    /// Above zero (on a CUDA card) live ticks run on that copy and never wait for a batch
    /// diarization unit; zero shares the batch runner's copy, where a tick waits for the unit
    /// in flight.
    pub workspace_mb: u32,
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
    /// Periodic consolidation: re-cluster the session's recent speech and join a speaker the
    /// online clustering split, announced as `speaker_relabel`. Off by default until the online
    /// DER and label-stability measurement on AMI dev asks for it.
    pub consolidation: bool,
    /// Stream time between two consolidation passes, ms.
    pub consolidation_every_ms: u32,
    /// Trailing stream time a pass re-clusters, ms; at least one pass interval.
    pub consolidation_span_ms: u32,
    /// Raw cosine at or above which two pieces of speech may share a cluster (complete linkage).
    pub consolidation_min_cosine: f64,
    /// How much closer, in raw cosine, a joined speaker must be to the one it joins than to any
    /// other speaker; a join also needs two passes in a row to agree.
    pub relabel_margin: f64,
}

/// The bounds of the live voiceprint matcher: the host indexes it holds, and how its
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
    /// An index holding more profiles than this keeps a device copy that proposes candidates
    /// for the host to re-score; 0 keeps every index in host memory. The shipped 1000 is the T10
    /// lookup measurement (`live.vp.lookup_ms@100k`).
    pub device_index_above_profiles: u32,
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
    /// The latency bound of a re-decode engine's partials is `hop_ms` plus this, ms: the engine
    /// answers once per hop, so a partial trails its audio by up to a hop plus the decode. The
    /// streaming engine keeps the thresholds file's first-word bound. See
    /// [`LiveRedecodeConfig::partial_lag_bound_ms`].
    pub partial_lag_slack_ms: u32,
    /// Whisper's own choices.
    pub whisper: LiveRedecodeWhisper,
}

impl LiveRedecodeConfig {
    /// The p95 bound, ms, on the client-side lag of a re-decode engine's partials: its own cadence
    /// (`hop_ms`) plus `partial_lag_slack_ms` (1500 ms at the shipped values).
    #[must_use]
    pub fn partial_lag_bound_ms(&self) -> f64 {
        f64::from(self.hop_ms) + f64::from(self.partial_lag_slack_ms)
    }
}

/// How live Whisper commits words.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LiveRedecodeWhisper {
    /// `local_agreement` (LocalAgreement-2, what two consecutive re-decodes agree on) or
    /// `align_att` (AlignAtt, Papi et al., Interspeech 2023: what the decoder's cross-attention
    /// says it has heard, committed at once). AlignAtt ships: the same WER as LocalAgreement-2
    /// with words final about twice as soon (the measurement is in `defaults.toml`).
    pub commit_policy: LiveCommitPolicy,
    /// AlignAtt: a token whose attention falls this many frames of 20 ms or fewer before the end
    /// of the audio is not committed yet (the reference's `--frame_threshold`, 25).
    pub frame_threshold: u32,
}

/// The commit policy of live Whisper.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum LiveCommitPolicy {
    /// LocalAgreement-2.
    LocalAgreement,
    /// AlignAtt.
    AlignAtt,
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

/// The silence lengths of the re-decode engines (600 ms).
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

    /// Every configured live slot: streaming and re-decode.
    #[must_use]
    pub(crate) const fn total_slots(&self) -> u32 {
        self.max_streams
            .saturating_add(self.max_redecode_sessions.parakeet)
            .saturating_add(self.max_redecode_sessions.whisper)
    }

    /// The sessions the live reserve holds memory for: `reserved_streams`, `max_streams` when
    /// unset, never more than the configured slots.
    #[must_use]
    pub fn reserved_sessions(&self) -> u32 {
        self.reserved_streams
            .unwrap_or(self.max_streams)
            .min(self.total_slots())
    }

    /// The live reserve, MiB: [`Self::reserved_sessions`] times `stream_vram_mb`. Committed on
    /// the card from the start, so it is a term of the budget check.
    #[must_use]
    pub fn reserve_mb(&self) -> u64 {
        u64::from(self.reserved_sessions()).saturating_mul(self.stream_vram_mb)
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

/// How batch work yields to open live sessions (`live.control`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum LiveControl {
    /// The live-open cap alone: while a session is open every batch model runs at its
    /// `live_open_max_batch`.
    Static,
    /// The live-open cap, shrunk further while live latency is over its budget and grown back
    /// when it recovers (`live.aimd`).
    Aimd,
}

/// The engines whose live latency the control loop can watch: every live engine reports it
/// (`ot_engine_live_chunk_latency_seconds{engine}`: the streaming engine's tick, a re-decode
/// engine's window from queued to answered).
pub(crate) const LIVE_TICK_ENGINES: &[&str] = &["nvidia_streaming", "parakeet", "whisper"];

/// The live control loop (`live.aimd`): additive increase, multiplicative decrease of the share
/// of `live_open_max_batch` batches may use while a session is open.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LiveAimdConfig {
    /// How often the loop judges the latency, and the span one judgement reads, ms.
    pub window_ms: u64,
    /// The share's resolution: one recovery adds `1 / steps` of `live_open_max_batch`.
    pub steps: u32,
    /// Healthy windows in a row before the share grows one step.
    pub recover_windows: u32,
    /// Ticks a window needs before its p95 counts; fewer carry over to the next window.
    pub min_samples: u64,
    /// The p95 each watched engine's tick must stay under, ms, by engine
    /// (`LIVE_TICK_ENGINES`).
    pub budget_ms: BTreeMap<String, u64>,
}

impl LiveConfig {
    /// What is wrong with `control` and `aimd`, as `(key, value, message)`.
    #[must_use]
    pub(crate) fn control_problems(&self) -> Vec<(String, String, String)> {
        let a = &self.aimd;
        let mut out = Vec::new();
        let mut range = |key: &str, value: u64, lo: u64, hi: u64| {
            if !(lo..=hi).contains(&value) {
                out.push((
                    format!("live.aimd.{key}"),
                    value.to_string(),
                    format!("must be between {lo} and {hi}"),
                ));
            }
        };
        range("window_ms", a.window_ms, 100, 60_000);
        range("steps", a.steps.into(), 1, 1_000);
        range("recover_windows", a.recover_windows.into(), 1, 100);
        range("min_samples", a.min_samples, 1, 10_000);
        for (engine, &ms) in &a.budget_ms {
            range(&format!("budget_ms.{engine}"), ms, 1, 60_000);
        }
        for engine in a.budget_ms.keys() {
            if !LIVE_TICK_ENGINES.contains(&engine.as_str()) {
                out.push((
                    format!("live.aimd.budget_ms.{engine}"),
                    engine.clone(),
                    format!("only these engines report a latency: {LIVE_TICK_ENGINES:?}"),
                ));
            }
        }
        let slots = |engine: &str| match engine {
            "nvidia_streaming" => self.max_streams,
            "parakeet" => self.max_redecode_sessions.parakeet,
            "whisper" => self.max_redecode_sessions.whisper,
            _ => 0,
        };
        let watched = a.budget_ms.keys().any(|e| slots(e) > 0);
        if self.control == LiveControl::Aimd && !watched {
            out.push((
                "live.control".to_owned(),
                "aimd".to_owned(),
                "the loop would watch nothing: no engine in live.aimd.budget_ms has a live slot"
                    .to_owned(),
            ));
        }
        out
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
