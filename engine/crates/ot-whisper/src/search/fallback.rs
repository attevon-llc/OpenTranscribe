//! Temperature fallback: which attempt a window gets next, and which result it keeps.
//!
//! A port of faster-whisper's `generate_with_fallback` (`transcribe.py:1402-1530`). The lane
//! (LN-C2) asks [`FallbackPlan::first`] how to admit a window, decodes it, reports the
//! attempt's [`Quality`] to [`FallbackPlan::record`] and either re-admits the window with the
//! returned [`Attempt`] or keeps the result the plan names.
//!
//! **Off by default** (plan F12, DN-4): with [`DecodeOptions::fallback`] `None` a window is
//! decoded once, by beam search, and kept whatever its quality, which is what v0.7.0's batched
//! pipeline does. That pipeline passes `temperatures[0]` to CTranslate2 but leaves
//! `sampling_topk` at 1, so CTranslate2 uses its best-candidate sampler and the temperature has
//! no effect (`src/decoding.cc:1067-1074` at v4.8.4).

use super::options::{DecodeOptions, FallbackOptions};
use super::quality::Quality;

/// How one attempt decodes the window.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Attempt {
    /// Beam search (greedy at width 1), at temperature 0.
    Beam {
        /// Beam width.
        width: u32,
        /// Beam patience.
        patience: f64,
    },
    /// `best_of` sampled rows at `temperature`, full distribution (`sampling_topk=0`).
    Sample {
        /// Sampling temperature.
        temperature: f64,
        /// Sampled rows.
        best_of: u32,
    },
}

/// What to do after an attempt.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Next {
    /// Decode the window again.
    Retry(Attempt),
    /// Keep the result of attempt `attempt` (0-based). `temperature` is the LAST temperature
    /// tried, which faster-whisper reports even when it keeps an earlier result.
    Keep {
        /// Index of the kept attempt.
        attempt: usize,
        /// Temperature to report for the window.
        temperature: f64,
    },
}

/// The fallback state of one window.
#[derive(Debug, Clone)]
pub struct FallbackPlan {
    beam: Attempt,
    fallback: Option<FallbackOptions>,
    tried: Vec<Quality>,
}

impl FallbackPlan {
    /// A window's plan under validated options.
    #[must_use]
    pub fn new(options: &DecodeOptions) -> Self {
        Self {
            beam: Attempt::Beam {
                width: options.beam_size,
                patience: options.patience,
            },
            fallback: options.fallback.clone(),
            tried: Vec::new(),
        }
    }

    /// The first attempt.
    #[must_use]
    pub fn first(&self) -> Attempt {
        self.attempt_at(0)
    }

    fn temperature_at(&self, index: usize) -> f64 {
        self.fallback
            .as_ref()
            .and_then(|f| f.temperatures.get(index).copied())
            .unwrap_or(0.0)
    }

    /// `temperature > 0` samples, otherwise beam search (`transcribe.py:1432-1444`).
    fn attempt_at(&self, index: usize) -> Attempt {
        let temperature = self.temperature_at(index);
        match &self.fallback {
            Some(f) if temperature > 0.0 => Attempt::Sample {
                temperature,
                best_of: f.best_of,
            },
            _ => self.beam,
        }
    }

    /// Records the quality of the attempt just decoded and says what comes next.
    pub fn record(&mut self, quality: Quality) -> Next {
        self.tried.push(quality);
        let index = self.tried.len() - 1;
        let temperature = self.temperature_at(index);
        let Some(fallback) = &self.fallback else {
            return Next::Keep {
                attempt: index,
                temperature,
            };
        };
        if !quality.needs_fallback(fallback) {
            return Next::Keep {
                attempt: index,
                temperature,
            };
        }
        if index + 1 < fallback.temperatures.len() {
            return Next::Retry(self.attempt_at(index + 1));
        }
        Next::Keep {
            attempt: self.best_failed_attempt(fallback),
            temperature,
        }
    }

    /// Every attempt failed: the highest average log probability among the results under the
    /// compression threshold, or among all of them when none is (`transcribe.py:1517-1520`).
    /// Like Python's `max`, the first of equal values wins and NaN never replaces a value.
    fn best_failed_attempt(&self, fallback: &FallbackOptions) -> usize {
        let below: Vec<usize> = match fallback.compression_ratio_threshold {
            Some(t) => (0..self.tried.len())
                .filter(|i| self.tried[*i].compression_ratio <= t)
                .collect(),
            None => Vec::new(),
        };
        let pool: Vec<usize> = if below.is_empty() {
            (0..self.tried.len()).collect()
        } else {
            below
        };
        let mut best = pool[0];
        for &i in &pool[1..] {
            if self.tried[i].avg_logprob > self.tried[best].avg_logprob {
                best = i;
            }
        }
        best
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn options(fallback: Option<FallbackOptions>) -> DecodeOptions {
        DecodeOptions {
            fallback,
            ..DecodeOptions::faster_whisper_batched(Vec::new())
        }
    }

    fn q(avg_logprob: f64, compression_ratio: f64) -> Quality {
        Quality {
            avg_logprob,
            compression_ratio,
            no_speech_prob: 0.0,
        }
    }

    #[test]
    fn batched_default_matches_faster_whisper_no_fallback() {
        let mut plan = FallbackPlan::new(&options(None));
        assert_eq!(
            plan.first(),
            Attempt::Beam {
                width: 5,
                patience: 1.0
            }
        );
        // However bad the result, it is kept: v0.7.0's batched pipeline never falls back.
        assert_eq!(
            plan.record(q(-9.0, 9.0)),
            Next::Keep {
                attempt: 0,
                temperature: 0.0
            }
        );
    }

    #[test]
    fn failing_attempts_step_through_the_temperatures() {
        let mut plan =
            FallbackPlan::new(&options(Some(FallbackOptions::faster_whisper_defaults())));
        assert!(matches!(plan.first(), Attempt::Beam { .. }));
        let next = plan.record(q(-2.0, 1.0));
        assert_eq!(
            next,
            Next::Retry(Attempt::Sample {
                temperature: 0.2,
                best_of: 5
            })
        );
        assert_eq!(
            plan.record(q(-0.3, 1.2)),
            Next::Keep {
                attempt: 1,
                temperature: 0.2
            }
        );
    }

    #[test]
    fn when_all_fail_the_best_result_under_the_ratio_wins_with_the_last_temperature() {
        let fallback = FallbackOptions {
            temperatures: vec![0.0, 0.5, 1.0],
            ..FallbackOptions::faster_whisper_defaults()
        };
        let mut plan = FallbackPlan::new(&options(Some(fallback)));
        plan.record(q(-0.1, 3.0)); // best log prob but too repetitive
        plan.record(q(-1.8, 1.0));
        assert_eq!(
            plan.record(q(-1.5, 2.0)),
            Next::Keep {
                attempt: 2,
                temperature: 1.0
            }
        );
    }

    #[test]
    fn a_ratio_equal_to_the_threshold_counts_as_below_it() {
        let fallback = FallbackOptions {
            temperatures: vec![0.0, 0.5],
            ..FallbackOptions::faster_whisper_defaults()
        };
        let mut plan = FallbackPlan::new(&options(Some(fallback)));
        plan.record(q(-2.0, 2.4)); // fails on log prob only; 2.4 is not above 2.4
        assert_eq!(
            plan.record(q(-1.5, 3.0)),
            Next::Keep {
                attempt: 0,
                temperature: 0.5
            }
        );
    }

    #[test]
    fn all_repetitive_falls_back_to_every_result_and_the_first_maximum() {
        let fallback = FallbackOptions {
            temperatures: vec![0.0, 0.5],
            ..FallbackOptions::faster_whisper_defaults()
        };
        let mut plan = FallbackPlan::new(&options(Some(fallback)));
        plan.record(q(-0.4, 3.0));
        assert_eq!(
            plan.record(q(-0.4, 3.5)),
            Next::Keep {
                attempt: 0,
                temperature: 0.5
            }
        );
    }
}
