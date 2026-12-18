//! Live WebSocket protocol v1 (`/v1/live`), the wire types.
//!
//! These serde types are the source of the protocol: `live_schema` exports them as
//! `engine/proto/ot_engine/live/v1/live.schema.json` and a hook fails when that file drifts.
//! Client messages refuse unknown fields (close 4400); server events are only ever written.
//!
//! The binary audio frame is not JSON: [`AudioHeader`] parses its 20-byte header.

use schemars::JsonSchema;
use serde::{Deserialize, Serialize};

/// The subprotocol the engine answers with.
pub(crate) const PROTOCOL: &str = "ot-live.v1";
/// Prefix of the second offered subprotocol, which carries the live token.
pub(crate) const TOKEN_PROTOCOL_PREFIX: &str = "ot-live.token.";
/// The only protocol version (`start.v`).
pub(crate) const VERSION: u32 = 1;
/// The only sample rate the engine accepts.
pub const SAMPLE_RATE: u32 = 16_000;
/// Smallest audio payload: 20 ms of PCM16 mono at 16 kHz.
pub(crate) const MIN_PAYLOAD_BYTES: usize = 640;
/// Largest audio payload: 200 ms of PCM16 mono at 16 kHz.
pub(crate) const MAX_PAYLOAD_BYTES: usize = 6_400;

/// Encoder frames of lookahead (80 ms each) a session may ask the NVIDIA streaming engine for:
/// every value a streaming model set was trained with (scriptrs `StreamingConfig::lookahead`),
/// 0, 1, 6 or 13 for Nemotron Speech Streaming EN and 0, 3, 6 or 13 for Nemotron 3.5 ASR
/// Streaming, chunks of 80, 160, 320, 560 or 1120 ms. The engine serves one set and runs a session
/// only at that set's (`ot_engine_config::LiveStreamingSet::lookaheads`); a server test holds this
/// list to the sets' together.
pub const STREAMING_LOOKAHEADS: [u32; 5] = [0, 1, 3, 6, 13];

/// A live ASR engine a session can run on.
#[derive(
    Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord, Serialize, Deserialize, JsonSchema,
)]
#[serde(rename_all = "snake_case")]
pub enum LiveEngineKind {
    /// The NVIDIA streaming model (opt-in).
    NvidiaStreaming,
    /// Parakeet, re-decoded with LocalAgreement-2.
    Parakeet,
    /// Whisper, re-decoded with LocalAgreement-2.
    Whisper,
}

impl LiveEngineKind {
    /// Every kind, in a fixed order (the slot table and metric prefill iterate it).
    pub const ALL: [Self; 3] = [Self::NvidiaStreaming, Self::Parakeet, Self::Whisper];

    /// The wire name, also the `engine` metric label.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::NvidiaStreaming => "nvidia_streaming",
            Self::Parakeet => "parakeet",
            Self::Whisper => "whisper",
        }
    }
}

/// The engine the client asks for in `start`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum EngineChoice {
    /// The engine picks from the token's `engs` (resolution table in `asr`).
    Auto,
    /// The NVIDIA streaming model.
    NvidiaStreaming,
    /// Parakeet re-decode.
    Parakeet,
    /// Whisper re-decode.
    Whisper,
}

impl EngineChoice {
    /// The kind asked for, or `None` for `auto`.
    #[must_use]
    pub(crate) const fn kind(self) -> Option<LiveEngineKind> {
        match self {
            Self::Auto => None,
            Self::NvidiaStreaming => Some(LiveEngineKind::NvidiaStreaming),
            Self::Parakeet => Some(LiveEngineKind::Parakeet),
            Self::Whisper => Some(LiveEngineKind::Whisper),
        }
    }
}

/// Audio encoding of the binary frames; v1 has one.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum AudioFormat {
    /// Signed 16-bit little-endian PCM, mono.
    PcmS16le,
}

/// A text frame from the browser.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(tag = "type", rename_all = "snake_case", deny_unknown_fields)]
pub enum ClientMsg {
    /// Opens the session; must arrive within 5 s of the upgrade.
    Start {
        /// Protocol version; must be `VERSION`.
        v: u32,
        /// BCP-47 language or `auto`.
        language: String,
        /// The engine asked for.
        engine: EngineChoice,
        /// Look-ahead the client accepts for partials, ms.
        lookahead_ms: u32,
        /// Encoder frames (80 ms each) of lookahead the NVIDIA streaming engine runs the session
        /// at, one its model was trained with: 0, 1, 6 or 13 for the English model (chunks of 80,
        /// 160, 560 or 1120 ms), 0, 3, 6 or 13 for the multilingual one (80, 320, 560 or
        /// 1120 ms); more is more accurate and later. Absent for the engine's configured value
        /// (`live.streaming.lookahead`). Any other value closes the socket 4400: one no model
        /// takes at once, one the served model does not take with an `error` (`lookahead`) when
        /// the session resolves to it. The re-decode engines ignore it.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        lookahead: Option<u32>,
        /// Must be [`SAMPLE_RATE`].
        sample_rate: u32,
        /// Must be `pcm_s16le`.
        format: AudioFormat,
        /// The client's frame duration, ms (20–200).
        frame_ms: u32,
    },
    /// Clock probe; answered with a server `clock` event.
    Clock {
        /// Client send time, Unix µs.
        t0_us: u64,
    },
    /// The user confirmed (or cleared) an identity for a generic speaker through the Python API.
    Pin {
        /// Generic speaker number.
        speaker: u32,
        /// The confirmed profile, or `null` to clear.
        profile_uuid: Option<String>,
    },
    /// Ends the session normally. A struct variant so that `deny_unknown_fields` holds for it
    /// too (serde ignores extra fields beside the tag of a unit variant).
    Stop {},
}

/// One word with its times in session seconds.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct Word {
    /// The word text.
    pub w: String,
    /// Start, session seconds.
    pub start: f64,
    /// End, session seconds.
    pub end: f64,
    /// Confidence 0–1.
    pub conf: f32,
    /// Generic speaker number, on a `final` word whose time the diarizer has settled (the turn
    /// it overlaps most, the batch assembly's rule); absent otherwise, and then the client takes
    /// the word's speaker from the `turn` events.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub speaker: Option<u32>,
}

/// How the session's ASR commits words.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum CommitPolicy {
    /// The streaming model's own finals.
    Streaming,
    /// Re-decode with LocalAgreement-2.
    LocalAgreement2,
    /// Whisper, committing by AlignAtt (where the decoder's attention says it has heard).
    AlignAtt,
    /// No ASR (diarization only).
    None,
}

/// Expected latency of the chosen engine.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum LatencyClass {
    /// Streaming.
    Low,
    /// Parakeet re-decode.
    Medium,
    /// Whisper re-decode.
    High,
}

/// State of the session's voiceprint matching.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum VoiceprintState {
    /// Matching.
    Ready,
    /// The index is loading.
    Loading,
    /// Paused (index stale, being re-validated).
    Paused,
    /// Not used in this session.
    Off,
}

/// How a HIGH match is shown (the token's `idp`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum IdentityDisplay {
    /// HIGH shows the name, marked unconfirmed.
    NameUnconfirmed,
    /// Every match is a suggestion needing a click.
    SuggestionOnly,
}

/// When captions are shown (the token's `txt`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum Captions {
    /// `partial` and `final` are sent.
    Live,
    /// No text events; speaker events still are.
    AfterSession,
}

/// Limits announced in `ready`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct Limits {
    /// Hard session duration, s.
    pub max_s: u32,
    /// Largest audio frame, ms.
    pub max_frame_ms: u32,
    /// Audio the client may keep unsent, ms.
    pub send_buffer_ms: u32,
}

/// Why a speaker number changed.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum RelabelReason {
    /// Periodic consolidation.
    Consolidation,
    /// Two speakers merged.
    Merge,
}

/// Confidence band of a suggestion.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum Band {
    /// HIGH band.
    High,
    /// MEDIUM band.
    Medium,
}

/// Why a shown identity was withdrawn.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum WithdrawReason {
    /// The score fell below the band minus hysteresis.
    Hysteresis,
    /// The profile was deleted.
    ProfileDeleted,
    /// The index no longer matches the owner's scope.
    IndexStale,
}

/// What a `degraded` event reports.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum DegradedWhat {
    /// Partials were not produced for a span.
    PartialsSkipped,
    /// A span was skipped for ASR and diarization (the archive kept it).
    AsrSkipped,
    /// No ASR engine serves the language; diarization only.
    NoEngineForLanguage,
    /// The session's audio is waiting to be saved on the server (the store is slow); nothing is
    /// lost yet. `recovered` follows once the queue has drained; it may then be sent again.
    ArchiveDelayed,
    /// Part of the session's audio could not be saved on the server; `from`/`to` is the first
    /// such span. Sent once. The browser's backup is the copy for that span.
    ArchiveLost,
}

/// Why the engine answered `busy`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum BusyReason {
    /// No free sequence slot.
    LiveSlots,
    /// No VRAM for the session.
    Vram,
    /// The model is still loading.
    ModelLoading,
}

impl BusyReason {
    /// The wire name, also the `reason` metric label.
    #[must_use]
    pub(crate) const fn as_str(self) -> &'static str {
        match self {
            Self::LiveSlots => "live_slots",
            Self::Vram => "vram",
            Self::ModelLoading => "model_loading",
        }
    }
}

/// Why a session ended.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum EndReason {
    /// The client sent `stop`.
    ClientStop,
    /// `max_s` reached.
    MaxDuration,
    /// No audio for `live.max_session_idle_ms`.
    Idle,
    /// Revoked on `live_control`.
    Revoked,
    /// The engine is shutting down.
    EngineShutdown,
    /// The socket or the reader was lost.
    ClientLost,
}

impl EndReason {
    /// The wire name (also stored by Python as `end_reason`).
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::ClientStop => "client_stop",
            Self::MaxDuration => "max_duration",
            Self::Idle => "idle",
            Self::Revoked => "revoked",
            Self::EngineShutdown => "engine_shutdown",
            Self::ClientLost => "client_lost",
        }
    }
}

/// A server event; serialised inside a [`ServerFrame`] that adds `seq` and `t`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum ServerEvent {
    /// Sent once after `start`.
    Ready {
        /// The live session.
        session_uuid: String,
        /// The ASR engine, or `null` when the session is diarization only.
        engine: Option<LiveEngineKind>,
        /// Why that engine (the `auto` resolution row, or `requested`).
        engine_reason: String,
        /// The model id.
        model: String,
        /// The session tick, ms.
        tick_ms: u32,
        /// How words are committed.
        commit_policy: CommitPolicy,
        /// Expected latency.
        latency_class: LatencyClass,
        /// Voiceprint state at start.
        voiceprints: VoiceprintState,
        /// How identities are shown.
        identity_display: IdentityDisplay,
        /// When captions are shown.
        captions: Captions,
        /// Session limits.
        limits: Limits,
    },
    /// The unstable tail of an utterance; replaces the previous partial of that `utt`.
    Partial {
        /// Utterance number.
        utt: u64,
        /// Revision of this utterance's partial.
        rev: u64,
        /// The text.
        text: String,
        /// The words.
        words: Vec<Word>,
    },
    /// Committed words, appended at word index `idx`. Immutable.
    Final {
        /// Utterance number.
        utt: u64,
        /// Index of the first word in the utterance.
        idx: u64,
        /// The words.
        words: Vec<Word>,
        /// Generic speaker number, when known.
        speaker: Option<u32>,
        /// End of utterance.
        eou: bool,
    },
    /// Who spoke when.
    Turn {
        /// Start, session seconds.
        start: f64,
        /// End, session seconds.
        end: f64,
        /// Generic speaker number.
        speaker: u32,
        /// Still subject to change.
        provisional: bool,
    },
    /// A new generic speaker number.
    Speaker {
        /// The number.
        speaker: u32,
        /// When first heard, session seconds.
        first_heard: f64,
    },
    /// The only way a speaker number changes.
    SpeakerRelabel {
        /// Old number.
        from: u32,
        /// New number.
        to: u32,
        /// Why.
        reason: RelabelReason,
    },
    /// A HIGH match shown with its name, unconfirmed (`idp = name_unconfirmed`).
    SpeakerIdentity {
        /// Generic speaker number.
        speaker: u32,
        /// The matched profile.
        profile_uuid: String,
        /// Score.
        confidence: f32,
        /// Always `true`.
        unconfirmed: bool,
    },
    /// A match the user must confirm.
    SpeakerSuggestion {
        /// Generic speaker number.
        speaker: u32,
        /// The suggested profile.
        profile_uuid: String,
        /// Score.
        confidence: f32,
        /// Band.
        band: Band,
        /// Margin over the second best.
        margin: f32,
        /// Speech evidence, s.
        evidence_s: f32,
    },
    /// Remove a shown identity or suggestion now.
    SpeakerIdentityWithdrawn {
        /// Generic speaker number.
        speaker: u32,
        /// The withdrawn profile.
        profile_uuid: String,
        /// Why.
        reason: WithdrawReason,
    },
    /// The voiceprint index state changed.
    Voiceprints {
        /// New state.
        state: VoiceprintState,
        /// Profiles loaded.
        profiles: u32,
    },
    /// Non-terminal degradation; the batch pass covers the gap.
    Degraded {
        /// What degraded.
        what: DegradedWhat,
        /// Span start, session seconds.
        #[serde(skip_serializing_if = "Option::is_none")]
        from: Option<f64>,
        /// Span end, session seconds.
        #[serde(skip_serializing_if = "Option::is_none")]
        to: Option<f64>,
    },
    /// A degradation reported by `degraded` is over (today only `archive_delayed`: the
    /// archive caught up). A `degraded` that never recovers gets no `recovered`.
    Recovered {
        /// What recovered.
        what: DegradedWhat,
    },
    /// Reply to a client `clock`.
    Clock {
        /// The client's send stamp, echoed.
        t0_us: u64,
        /// Server receive time, Unix µs.
        t1_us: u64,
        /// Server send time, Unix µs.
        t2_us: u64,
    },
    /// No capacity; followed by close 1013.
    Busy {
        /// Retry hint, ms.
        retry_after_ms: u32,
        /// Why.
        reason: BusyReason,
    },
    /// An error; fatal ones are followed by a close.
    Error {
        /// Machine-readable code.
        code: String,
        /// Human-readable message (English, for logs).
        message: String,
        /// Whether a close follows.
        fatal: bool,
    },
    /// The session ended; followed by close 1000.
    Ended {
        /// Why.
        reason: EndReason,
        /// Session length, s.
        duration_s: f64,
        /// The media file of the session.
        file_uuid: String,
        /// Words committed.
        final_words: u64,
    },
}

impl ServerEvent {
    /// A `partial` may be dropped when the outbound channel is full; nothing else may.
    #[must_use]
    pub(crate) const fn droppable(&self) -> bool {
        matches!(self, Self::Partial { .. })
    }
}

/// What goes on the wire: an event with its sequence number and emission time.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
pub struct ServerFrame {
    /// Strictly increasing per session.
    pub seq: u64,
    /// Session seconds at emission.
    pub t: f64,
    /// The event (its `type` and fields sit beside `seq` and `t`).
    #[serde(flatten)]
    pub event: ServerEvent,
}

/// The whole protocol, the root of the exported schema.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct LiveWire {
    /// A text frame from the client.
    pub client: ClientMsg,
    /// A text frame from the server.
    pub server: ServerFrame,
}

/// WebSocket close codes (RFC 6455 §7.4; 4000–4999 are private use).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum CloseCode {
    /// 1000 normal.
    Normal,
    /// 1013 try again later (busy).
    Busy,
    /// 4003 token invalid, expired or replayed.
    TokenInvalid,
    /// 4004 session revoked (same number as `/api/ws`).
    Revoked,
    /// 4400 protocol error.
    Protocol,
    /// 4403 origin not allowed.
    Origin,
    /// 4408 no `start` in time, or the client stopped reading.
    Timeout,
    /// 4413 frame too large.
    TooLarge,
    /// 4429 audio faster than real time beyond the ring.
    TooFast,
}

impl CloseCode {
    /// The numeric code.
    #[must_use]
    pub(crate) const fn code(self) -> u16 {
        match self {
            Self::Normal => 1000,
            Self::Busy => 1013,
            Self::TokenInvalid => 4003,
            Self::Revoked => 4004,
            Self::Protocol => 4400,
            Self::Origin => 4403,
            Self::Timeout => 4408,
            Self::TooLarge => 4413,
            Self::TooFast => 4429,
        }
    }
}

/// The 20-byte little-endian header of a binary audio frame.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct AudioHeader {
    /// Absolute index of the payload's first sample.
    pub first_sample_index: u64,
    /// Client send time, Unix µs.
    pub send_unix_us: u64,
}

/// A binary frame the engine refuses.
#[derive(Debug, Clone, Copy, PartialEq, Eq, thiserror::Error)]
pub enum FrameError {
    /// Shorter than the header, a wrong kind or version, non-zero flags, or an odd payload.
    #[error("malformed audio frame")]
    Malformed,
    /// Payload outside 640–6400 bytes.
    #[error("audio payload of {0} bytes is outside 640..=6400")]
    Size(usize),
}

impl FrameError {
    /// The close code the socket ends with.
    #[must_use]
    pub const fn close_code(self) -> CloseCode {
        match self {
            Self::Malformed => CloseCode::Protocol,
            Self::Size(n) if n > MAX_PAYLOAD_BYTES => CloseCode::TooLarge,
            Self::Size(_) => CloseCode::Protocol,
        }
    }
}

impl AudioHeader {
    /// Header length in bytes.
    pub(crate) const LEN: usize = 20;

    /// Splits a binary frame into its header and PCM payload.
    ///
    /// # Errors
    ///
    /// [`FrameError`] for a frame the engine refuses.
    pub fn parse(frame: &[u8]) -> Result<(Self, &[u8]), FrameError> {
        let (head, payload) = frame
            .split_at_checked(Self::LEN)
            .ok_or(FrameError::Malformed)?;
        let [kind, version, f0, f1, rest @ ..] = head else {
            return Err(FrameError::Malformed);
        };
        if *kind != 1 || *version != 1 || u16::from_le_bytes([*f0, *f1]) != 0 {
            return Err(FrameError::Malformed);
        }
        if !(MIN_PAYLOAD_BYTES..=MAX_PAYLOAD_BYTES).contains(&payload.len()) {
            return Err(FrameError::Size(payload.len()));
        }
        if payload.len() % 2 != 0 {
            return Err(FrameError::Malformed);
        }
        let (idx, send) = rest.split_at(8);
        let first_sample_index =
            u64::from_le_bytes(idx.try_into().map_err(|_| FrameError::Malformed)?);
        let send_unix_us = u64::from_le_bytes(send.try_into().map_err(|_| FrameError::Malformed)?);
        Ok((
            Self {
                first_sample_index,
                send_unix_us,
            },
            payload,
        ))
    }

    /// Writes the header (for clients and tests).
    #[must_use]
    pub fn encode(self) -> [u8; Self::LEN] {
        let mut out = [0_u8; Self::LEN];
        out[0] = 1;
        out[1] = 1;
        out[4..12].copy_from_slice(&self.first_sample_index.to_le_bytes());
        out[12..20].copy_from_slice(&self.send_unix_us.to_le_bytes());
        out
    }
}
