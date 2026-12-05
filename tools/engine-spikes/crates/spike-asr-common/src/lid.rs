//! Language-ID routing analysis (S9): given per-clip top-language probabilities from any LID
//! model (Whisper `detect_language` in Rust, SpeechBrain VoxLingua107 in Python, both writing
//! the same record shape), find the confidence threshold that sends no non-Parakeet language to
//! Parakeet, and what that costs in correctly routed clips.

use serde::{Deserialize, Serialize};

/// The 25 languages Parakeet TDT 0.6B v3 supports (NVIDIA model card).
pub const PARAKEET_V3_LANGUAGES: [&str; 25] = [
    "bg", "hr", "cs", "da", "nl", "en", "et", "fi", "fr", "de", "el", "hu", "it", "lv", "lt", "mt",
    "pl", "pt", "ro", "sk", "sl", "es", "sv", "ru", "uk",
];

/// One clip's LID output.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct LidRecord {
    /// Clip identifier.
    pub clip: String,
    /// Ground-truth language code.
    pub truth: String,
    /// Top-ranked `(language, probability)` pairs, best first.
    pub top: Vec<(String, f32)>,
}

impl LidRecord {
    fn best(&self) -> Option<&(String, f32)> {
        self.top.first()
    }
}

/// Outcome of routing at one threshold.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct RoutingAt {
    /// The probability threshold.
    pub threshold: f32,
    /// Non-Parakeet clips routed to Parakeet (wrong routes; the plan requires zero).
    pub wrong_routes: usize,
    /// Parakeet-language clips routed to Parakeet.
    pub correct_routes: usize,
    /// Parakeet-language clips sent to Whisper instead (the cost of the threshold).
    pub missed_routes: usize,
}

/// Start frames (10 ms each) of `probes` windows of `window` frames spread evenly over a clip
/// of `frames` frames: one probe is the first window, more probes cover start, middle and end.
/// A clip no longer than one window is probed once.
#[must_use]
pub fn probe_starts(frames: usize, window: usize, probes: usize) -> Vec<usize> {
    if probes <= 1 || frames <= window {
        return vec![0];
    }
    let span = frames - window;
    (0..probes)
        .map(|i| (span * i + (probes - 1) / 2) / (probes - 1))
        .collect()
}

/// Whether a clip goes to Parakeet: its top language is supported and the probability reaches
/// `threshold`.
fn routes_to_parakeet(record: &LidRecord, threshold: f32) -> bool {
    record
        .best()
        .is_some_and(|(lang, p)| PARAKEET_V3_LANGUAGES.contains(&lang.as_str()) && *p >= threshold)
}

/// Routing counts at `threshold`.
#[must_use]
pub fn routing_at(records: &[LidRecord], threshold: f32) -> RoutingAt {
    let mut at = RoutingAt {
        threshold,
        wrong_routes: 0,
        correct_routes: 0,
        missed_routes: 0,
    };
    for record in records {
        let supported = PARAKEET_V3_LANGUAGES.contains(&record.truth.as_str());
        match (supported, routes_to_parakeet(record, threshold)) {
            (false, true) => at.wrong_routes += 1,
            (true, true) => at.correct_routes += 1,
            (true, false) => at.missed_routes += 1,
            (false, false) => {}
        }
    }
    at
}

/// The smallest threshold on a 0.01 grid with zero wrong routes, with the routing it gives;
/// `None` when even 1.00 still misroutes a clip.
#[must_use]
pub fn zero_wrong_route_threshold(records: &[LidRecord]) -> Option<RoutingAt> {
    (0..=100)
        .map(|i| routing_at(records, i as f32 / 100.0))
        .find(|r| r.wrong_routes == 0)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rec(clip: &str, truth: &str, top: &[(&str, f32)]) -> LidRecord {
        LidRecord {
            clip: clip.to_owned(),
            truth: truth.to_owned(),
            top: top.iter().map(|(l, p)| ((*l).to_owned(), *p)).collect(),
        }
    }

    fn fixtures() -> Vec<LidRecord> {
        vec![
            rec("de1", "de", &[("de", 0.99)]),
            rec("fr1", "fr", &[("fr", 0.60)]),
            // Japanese clip the model wrongly believes is Russian at 0.70
            rec("ja1", "ja", &[("ru", 0.70), ("ja", 0.20)]),
            rec("zh1", "zh", &[("zh", 0.95)]),
        ]
    }

    #[test]
    fn probes_spread_evenly_and_short_clips_probe_once() {
        assert_eq!(probe_starts(9000, 3000, 1), vec![0]);
        assert_eq!(probe_starts(9000, 3000, 3), vec![0, 3000, 6000]);
        assert_eq!(probe_starts(2000, 3000, 3), vec![0]);
        assert_eq!(probe_starts(4000, 3000, 2), vec![0, 1000]);
    }

    #[test]
    fn counts_split_into_wrong_correct_and_missed() {
        let at = routing_at(&fixtures(), 0.5);
        assert_eq!(
            (at.wrong_routes, at.correct_routes, at.missed_routes),
            (1, 2, 0)
        );
        let strict = routing_at(&fixtures(), 0.8);
        assert_eq!(
            (
                strict.wrong_routes,
                strict.correct_routes,
                strict.missed_routes
            ),
            (0, 1, 1)
        );
    }

    #[test]
    fn the_threshold_search_finds_the_first_zero_wrong_route_value() {
        let best = zero_wrong_route_threshold(&fixtures()).unwrap();
        assert_eq!(best.threshold, 0.71);
        assert_eq!(best.wrong_routes, 0);
        assert_eq!(best.correct_routes, 1);
    }

    #[test]
    fn no_threshold_exists_when_a_wrong_route_is_certain() {
        let records = vec![rec("ja", "ja", &[("ru", 1.0)])];
        assert!(zero_wrong_route_threshold(&records).is_none());
    }
}
