//! The live engines whose capacity is measured, and the configuration key that limits each.

use clap::ValueEnum;
use ot_engine_config::LiveConfig;
use serde::Serialize;

/// A live engine (`start.engine` of protocol v1, without `auto`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, ValueEnum, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Engine {
    /// The NVIDIA streaming model: `live.max_streams`.
    NvidiaStreaming,
    /// Parakeet re-decode: `live.max_redecode_sessions.parakeet`.
    Parakeet,
    /// Whisper re-decode: `live.max_redecode_sessions.whisper`.
    Whisper,
}

impl Engine {
    /// Every engine, in the order the report lists them.
    pub const ALL: [Self; 3] = [Self::NvidiaStreaming, Self::Parakeet, Self::Whisper];

    /// The name a load mix and the protocol use.
    #[must_use]
    pub const fn name(self) -> &'static str {
        match self {
            Self::NvidiaStreaming => "nvidia_streaming",
            Self::Parakeet => "parakeet",
            Self::Whisper => "whisper",
        }
    }

    /// The configuration key whose value is this engine's capacity.
    #[must_use]
    pub const fn key(self) -> &'static str {
        match self {
            Self::NvidiaStreaming => "live.max_streams",
            Self::Parakeet => "live.max_redecode_sessions.parakeet",
            Self::Whisper => "live.max_redecode_sessions.whisper",
        }
    }

    /// The slots `live` gives this engine.
    #[must_use]
    pub const fn slots(self, live: &LiveConfig) -> u32 {
        match self {
            Self::NvidiaStreaming => live.max_streams,
            Self::Parakeet => live.max_redecode_sessions.parakeet,
            Self::Whisper => live.max_redecode_sessions.whisper,
        }
    }

    /// Sets this engine's slots.
    pub const fn set_slots(self, live: &mut LiveConfig, slots: u32) {
        match self {
            Self::NvidiaStreaming => live.max_streams = slots,
            Self::Parakeet => live.max_redecode_sessions.parakeet = slots,
            Self::Whisper => live.max_redecode_sessions.whisper = slots,
        }
    }

    /// The server-side latency rows judged for this engine by default: the engine's own
    /// histograms. The re-decode engines export none, so they are judged by the client-side lag.
    #[must_use]
    pub const fn server_keys(self) -> &'static [&'static str] {
        match self {
            Self::NvidiaStreaming => &["live.streaming.chunk_ms"],
            Self::Parakeet | Self::Whisper => &[],
        }
    }
}
