//! The live engines whose capacity is measured, and the configuration key that limits each.

use clap::ValueEnum;
use ot_engine_config::LiveConfig;
use serde::Serialize;

/// A live engine (`start.engine` of protocol v1, without `auto`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, ValueEnum, Serialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Engine {
    /// The NVIDIA streaming model: `live.max_streams`.
    NvidiaStreaming,
    /// Parakeet re-decode: `live.max_redecode_sessions.parakeet`.
    Parakeet,
    /// Whisper re-decode: `live.max_redecode_sessions.whisper`.
    Whisper,
}

impl Engine {
    /// Every engine, in the order the report lists them.
    pub(crate) const ALL: [Self; 3] = [Self::NvidiaStreaming, Self::Parakeet, Self::Whisper];

    /// The name a load mix and the protocol use.
    #[must_use]
    pub(crate) const fn name(self) -> &'static str {
        match self {
            Self::NvidiaStreaming => "nvidia_streaming",
            Self::Parakeet => "parakeet",
            Self::Whisper => "whisper",
        }
    }

    /// The configuration key whose value is this engine's capacity.
    #[must_use]
    pub(crate) const fn key(self) -> &'static str {
        match self {
            Self::NvidiaStreaming => "live.max_streams",
            Self::Parakeet => "live.max_redecode_sessions.parakeet",
            Self::Whisper => "live.max_redecode_sessions.whisper",
        }
    }

    /// The slots `live` gives this engine.
    #[must_use]
    pub(crate) const fn slots(self, live: &LiveConfig) -> u32 {
        match self {
            Self::NvidiaStreaming => live.max_streams,
            Self::Parakeet => live.max_redecode_sessions.parakeet,
            Self::Whisper => live.max_redecode_sessions.whisper,
        }
    }

    /// Sets this engine's slots.
    pub(crate) const fn set_slots(self, live: &mut LiveConfig, slots: u32) {
        match self {
            Self::NvidiaStreaming => live.max_streams = slots,
            Self::Parakeet => live.max_redecode_sessions.parakeet = slots,
            Self::Whisper => live.max_redecode_sessions.whisper = slots,
        }
    }

    /// The p95 bound, ms, on the client-side transit of this engine's partials unless
    /// `--lag-bound` names one. A partial's transit is its arrival minus the send of the audio it
    /// was computed from: it is not a word latency and is not held to a word bound. A re-decode
    /// engine answers once per `live.redecode.hop_ms`, so its partials trail their audio by up to
    /// a hop plus the decode, and are held to that cadence plus
    /// `live.redecode.partial_lag_slack_ms` (1500 ms at the shipped values; owner decision
    /// 2026-12-08). The streaming engine has no transit bound: its word latency is judged on the
    /// engine's own `live.streaming.first_word_ms` row.
    #[must_use]
    pub(crate) fn partial_transit_bound_ms(self, live: &LiveConfig) -> Option<f64> {
        match self {
            Self::NvidiaStreaming => None,
            Self::Parakeet | Self::Whisper => Some(live.redecode.partial_lag_bound_ms()),
        }
    }

    /// The server-side latency rows judged for this engine by default: the engine's own
    /// histograms, bounded per lookahead (`--thresholds`). The re-decode engines have no word
    /// bound in the thresholds file yet, so they are judged by the client-side transit.
    #[must_use]
    pub(crate) const fn server_keys(self) -> &'static [&'static str] {
        match self {
            Self::NvidiaStreaming => &["live.streaming.chunk_ms", "live.streaming.first_word_ms"],
            Self::Parakeet | Self::Whisper => &[],
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_re_decode_engine_s_transit_bound_is_its_hop_plus_the_slack_and_streaming_has_none() {
        let mut live = crate::tune::testing::base_config().live;
        assert_eq!(live.redecode.hop_ms, 1000);
        for engine in [Engine::Parakeet, Engine::Whisper] {
            assert_eq!(engine.partial_transit_bound_ms(&live), Some(1500.0));
        }
        assert_eq!(
            Engine::NvidiaStreaming.partial_transit_bound_ms(&live),
            None
        );
        live.redecode.hop_ms = 2000;
        live.redecode.partial_lag_slack_ms = 300;
        assert_eq!(
            Engine::Whisper.partial_transit_bound_ms(&live),
            Some(2300.0)
        );
        assert!(
            Engine::NvidiaStreaming
                .server_keys()
                .contains(&"live.streaming.first_word_ms"),
            "streaming words are judged on the engine's own row"
        );
    }
}
