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

    /// The p95 bound, ms, on the client-side lag of this engine's partials unless `--lag-bound`
    /// names one. The bound is per engine family: the streaming engine emits a partial per chunk
    /// and is held to the first-word bound of the thresholds file (`first_word_ms`, 700); a
    /// re-decode engine answers once per `live.redecode.hop_ms`, so a partial trails its audio by
    /// up to a hop plus the decode, and it is held to its own cadence plus
    /// `live.redecode.partial_lag_slack_ms` (1500 ms at the shipped values).
    #[must_use]
    pub fn partial_lag_bound_ms(self, first_word_ms: f64, live: &LiveConfig) -> f64 {
        match self {
            Self::NvidiaStreaming => first_word_ms,
            Self::Parakeet | Self::Whisper => live.redecode.partial_lag_bound_ms(),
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_re_decode_engine_s_partial_bound_is_its_hop_plus_the_slack_and_streaming_keeps_700() {
        let mut live = crate::tune::testing::base_config().live;
        assert_eq!(live.redecode.hop_ms, 1000);
        for engine in [Engine::Parakeet, Engine::Whisper] {
            assert!((engine.partial_lag_bound_ms(700.0, &live) - 1500.0).abs() < f64::EPSILON);
        }
        assert!(
            (Engine::NvidiaStreaming.partial_lag_bound_ms(700.0, &live) - 700.0).abs()
                < f64::EPSILON
        );
        live.redecode.hop_ms = 2000;
        live.redecode.partial_lag_slack_ms = 300;
        assert!((Engine::Whisper.partial_lag_bound_ms(700.0, &live) - 2300.0).abs() < f64::EPSILON);
        assert!(
            (Engine::NvidiaStreaming.partial_lag_bound_ms(700.0, &live) - 700.0).abs()
                < f64::EPSILON
        );
    }
}
