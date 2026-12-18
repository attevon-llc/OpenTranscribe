//! The knobs the tuner sweeps, and the values each may take.
//!
//! A knob reads and writes the engine's own typed [`EngineConfig`], so a candidate is a real
//! configuration, checked by the loader's own validation, and a key that does not exist cannot
//! be tuned. The knobs per model are the dynamic batcher's (Triton's `batcher.md` vocabulary):
//!
//! - **shape**: `preferred_batch_sizes` and `max_batch` together. The engine captures one CUDA
//!   graph per preferred size, so this is also the graph-size sweep;
//! - **delay**: `max_queue_delay_us`;
//! - **live-open cap**: `live_open_max_batch`, the largest batch while a live session is open.
//!
//! `live.max_streams` and `live.max_redecode_sessions` are not swept: they are the advertised
//! capacity the mix is sized to, and the zero-`RESOURCE_EXHAUSTED` constraint verifies them.

use std::fmt;

use ot_engine_config::{BatchingConfig, EngineConfig, Resolvable};
use serde::Serialize;

/// Batch sizes tried for a model's largest batch.
const BATCH_LADDER: [u32; 8] = [1, 2, 4, 8, 12, 16, 24, 32];
/// Largest batch that also gets a power-of-two preferred ladder (`[1, 2, 4, .., m]`).
const LADDERED: [u32; 4] = [4, 8, 16, 32];
/// Queue delays tried, microseconds. 0 is Triton's default (send as soon as a batch can form).
const DELAYS_US: [u32; 6] = [0, 1_000, 2_000, 5_000, 10_000, 20_000];
const DIAR_FILES: [u32; 4] = [1, 2, 3, 4];
const EMBED_WINDOWS: [u32; 6] = [1, 2, 4, 8, 16, 32];

/// An ASR model with a dynamic batcher in the config.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum AsrModel {
    /// `models.whisper-large-v3-turbo`.
    Whisper,
    /// `models.parakeet-tdt-0_6b-v3`.
    Parakeet,
}

impl AsrModel {
    fn id(self) -> &'static str {
        match self {
            Self::Whisper => "whisper-large-v3-turbo",
            Self::Parakeet => "parakeet-tdt-0_6b-v3",
        }
    }

    fn batching(self, c: &EngineConfig) -> &BatchingConfig {
        match self {
            Self::Whisper => &c.models.whisper_large_v3_turbo.batching,
            Self::Parakeet => &c.models.parakeet_tdt_0_6b_v3.batching,
        }
    }

    fn batching_mut(self, c: &mut EngineConfig) -> &mut BatchingConfig {
        match self {
            Self::Whisper => &mut c.models.whisper_large_v3_turbo.batching,
            Self::Parakeet => &mut c.models.parakeet_tdt_0_6b_v3.batching,
        }
    }
}

/// One thing the tuner can change.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Knob {
    /// `preferred_batch_sizes` and `max_batch` of an ASR model.
    Shape(AsrModel),
    /// `max_queue_delay_us` of an ASR model.
    Delay(AsrModel),
    /// `live_open_max_batch` of an ASR model.
    LiveOpen(AsrModel),
    /// `models.speakrs-community1.diar.max_files_per_unit`.
    DiarUnit,
    /// `models.speakrs-community1.diar.max_queue_delay_us`.
    DiarDelay,
    /// `models.speakrs-community1.embed.max_windows_per_unit`.
    EmbedUnit,
    /// `models.speakrs-community1.embed.max_queue_delay_us`.
    EmbedDelay,
}

/// A value of a knob.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
#[serde(untagged)]
pub(crate) enum Setting {
    /// A batch shape.
    Shape {
        /// `preferred_batch_sizes`, ascending.
        preferred: Vec<u32>,
        /// `max_batch`.
        max: u32,
    },
    /// A count or a delay in microseconds.
    Count(u32),
}

impl fmt::Display for Setting {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Shape { preferred, max } => write!(f, "{preferred:?} max {max}"),
            Self::Count(n) => write!(f, "{n}"),
        }
    }
}

impl Knob {
    /// Every knob, in the order the search visits them: the shape first (it moves throughput the
    /// most and bounds the others), then delays, then the caps that protect the live rows.
    #[must_use]
    pub(crate) fn all() -> Vec<Self> {
        let asr = [AsrModel::Whisper, AsrModel::Parakeet];
        let mut knobs: Vec<Self> = asr.into_iter().map(Self::Shape).collect();
        knobs.extend([Self::DiarUnit, Self::EmbedUnit]);
        knobs.extend(asr.into_iter().map(Self::Delay));
        knobs.extend([Self::DiarDelay, Self::EmbedDelay]);
        knobs.extend(asr.into_iter().map(Self::LiveOpen));
        knobs
    }

    /// A stable name for reports and the cache.
    #[must_use]
    pub(crate) fn label(self) -> String {
        match self {
            Self::Shape(m) => format!("{}.batch_shape", m.id()),
            Self::Delay(m) => format!("{}.max_queue_delay_us", m.id()),
            Self::LiveOpen(m) => format!("{}.live_open_max_batch", m.id()),
            Self::DiarUnit => "speakrs-community1.diar.max_files_per_unit".to_owned(),
            Self::DiarDelay => "speakrs-community1.diar.max_queue_delay_us".to_owned(),
            Self::EmbedUnit => "speakrs-community1.embed.max_windows_per_unit".to_owned(),
            Self::EmbedDelay => "speakrs-community1.embed.max_queue_delay_us".to_owned(),
        }
    }

    /// The value now, or `None` while it is still `{ pending = ".." }`.
    #[must_use]
    pub(crate) fn get(self, c: &EngineConfig) -> Option<Setting> {
        let speakrs = &c.models.speakrs_community1;
        match self {
            Self::Shape(m) => {
                let b = m.batching(c);
                Some(Setting::Shape {
                    preferred: b.preferred_batch_sizes.value()?.clone(),
                    max: *b.max_batch.value()?,
                })
            }
            Self::Delay(m) => m
                .batching(c)
                .max_queue_delay_us
                .value()
                .map(|v| Setting::Count(*v)),
            Self::LiveOpen(m) => Some(Setting::Count(m.batching(c).live_open_max_batch)),
            Self::DiarUnit => speakrs
                .diar
                .max_files_per_unit
                .value()
                .map(|v| Setting::Count(*v)),
            Self::DiarDelay => speakrs
                .diar
                .max_queue_delay_us
                .value()
                .map(|v| Setting::Count(*v)),
            Self::EmbedUnit => speakrs
                .embed
                .max_windows_per_unit
                .value()
                .map(|v| Setting::Count(*v)),
            Self::EmbedDelay => speakrs
                .embed
                .max_queue_delay_us
                .value()
                .map(|v| Setting::Count(*v)),
        }
    }

    /// `c` with this knob set. A shape also lowers `live_open_max_batch` to the new `max_batch`
    /// when it would exceed it, because the loader refuses a cap above the batch.
    #[must_use]
    pub(crate) fn with(self, c: &EngineConfig, setting: &Setting) -> EngineConfig {
        let mut out = c.clone();
        match (self, setting) {
            (Self::Shape(m), Setting::Shape { preferred, max }) => {
                let b = m.batching_mut(&mut out);
                b.preferred_batch_sizes = Resolvable::Value(preferred.clone());
                b.max_batch = Resolvable::Value(*max);
                b.live_open_max_batch = b.live_open_max_batch.min(*max);
            }
            (Self::Delay(m), Setting::Count(n)) => {
                m.batching_mut(&mut out).max_queue_delay_us = Resolvable::Value(*n);
            }
            (Self::LiveOpen(m), Setting::Count(n)) => {
                m.batching_mut(&mut out).live_open_max_batch = *n
            }
            (Self::DiarUnit, Setting::Count(n)) => {
                out.models.speakrs_community1.diar.max_files_per_unit = Resolvable::Value(*n);
            }
            (Self::DiarDelay, Setting::Count(n)) => {
                out.models.speakrs_community1.diar.max_queue_delay_us = Resolvable::Value(*n);
            }
            (Self::EmbedUnit, Setting::Count(n)) => {
                out.models.speakrs_community1.embed.max_windows_per_unit = Resolvable::Value(*n);
            }
            (Self::EmbedDelay, Setting::Count(n)) => {
                out.models.speakrs_community1.embed.max_queue_delay_us = Resolvable::Value(*n);
            }
            _ => {}
        }
        out
    }

    /// The values to try, every one except the current. A value the loader would refuse
    /// (a batch above scriptrs' decoder rows, say) is still listed: the search skips it and the
    /// report says why.
    #[must_use]
    pub(crate) fn candidates(self, c: &EngineConfig) -> Vec<Setting> {
        let current = self.get(c);
        let all: Vec<Setting> = match self {
            Self::Shape(_) => shapes(),
            Self::Delay(_) | Self::DiarDelay | Self::EmbedDelay => {
                DELAYS_US.map(Setting::Count).to_vec()
            }
            Self::LiveOpen(m) => {
                let max = m.batching(c).max_batch.value().copied().unwrap_or(1);
                BATCH_LADDER
                    .iter()
                    .copied()
                    .filter(|n| *n <= max)
                    .map(Setting::Count)
                    .collect()
            }
            Self::DiarUnit => DIAR_FILES.map(Setting::Count).to_vec(),
            Self::EmbedUnit => EMBED_WINDOWS.map(Setting::Count).to_vec(),
        };
        all.into_iter()
            .filter(|s| Some(s) != current.as_ref())
            .collect()
    }
}

/// `[m]` for every ladder size, and `[1, 2, 4, .., m]` for the larger power-of-two ones.
fn shapes() -> Vec<Setting> {
    let mut out: Vec<Setting> = BATCH_LADDER
        .iter()
        .map(|&m| Setting::Shape {
            preferred: vec![m],
            max: m,
        })
        .collect();
    out.extend(LADDERED.iter().map(|&m| {
        Setting::Shape {
            preferred: std::iter::successors(Some(1_u32), |n| Some(n * 2))
                .take_while(|n| *n <= m)
                .collect(),
            max: m,
        }
    }));
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tune::testing::base_config;

    #[test]
    fn every_knob_reads_what_it_writes() {
        let base = base_config();
        for knob in Knob::all() {
            let current = knob.get(&base).unwrap();
            assert_eq!(knob.with(&base, &current), base, "{}", knob.label());
            for candidate in knob.candidates(&base) {
                let changed = knob.with(&base, &candidate);
                assert_eq!(knob.get(&changed), Some(candidate), "{}", knob.label());
            }
        }
    }

    #[test]
    fn a_candidate_list_never_holds_the_current_value() {
        let base = base_config();
        for knob in Knob::all() {
            let current = knob.get(&base);
            assert!(
                knob.candidates(&base)
                    .iter()
                    .all(|s| Some(s) != current.as_ref()),
                "{}",
                knob.label()
            );
        }
    }

    #[test]
    fn a_smaller_shape_lowers_the_live_open_cap_with_it() {
        let mut base = base_config();
        base.models
            .whisper_large_v3_turbo
            .batching
            .live_open_max_batch = 8;
        let small = Setting::Shape {
            preferred: vec![2],
            max: 2,
        };
        let out = Knob::Shape(AsrModel::Whisper).with(&base, &small);
        assert_eq!(
            out.models
                .whisper_large_v3_turbo
                .batching
                .live_open_max_batch,
            2
        );
    }

    #[test]
    fn the_ladder_shapes_double_up_to_their_max() {
        let ladder = shapes()
            .into_iter()
            .find(|s| matches!(s, Setting::Shape { preferred, .. } if preferred.len() > 1))
            .unwrap();
        assert_eq!(
            ladder,
            Setting::Shape {
                preferred: vec![1, 2, 4],
                max: 4
            }
        );
    }
}
