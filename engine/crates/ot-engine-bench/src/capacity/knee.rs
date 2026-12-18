//! The search for the highest session count that still meets the bounds.
//!
//! Capacity is monotonic in the number of sessions: if `n` sessions break a bound, so do more. The
//! search doubles from one session until a count breaks (or the ceiling is reached), then halves
//! the bracket between the last count that held and the first that broke, so it plays about
//! `2 * log2(capacity)` counts instead of every one. Every count it plays is kept for the report.

use serde::Serialize;

/// What one session count did.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
#[serde(tag = "result", rename_all = "snake_case")]
pub(crate) enum Verdict {
    /// Every bound held.
    Kept,
    /// At least one bound broke; each reason is one line.
    Broke {
        /// What broke.
        reasons: Vec<String>,
    },
}

/// One session count and its verdict.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub(crate) struct Trial {
    /// Concurrent sessions of the engine.
    pub sessions: u32,
    /// What happened.
    #[serde(flatten)]
    pub verdict: Verdict,
}

/// Where the search ended.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub(crate) struct Knee {
    /// The highest count that kept every bound; 0 when even one session broke one.
    pub kept: u32,
    /// The lowest count that broke a bound; `None` when the ceiling itself held (the card may keep
    /// more: raise the ceiling).
    pub broke_at: Option<u32>,
    /// Every count played, in the order it was played.
    pub trials: Vec<Trial>,
}

/// Finds the knee below `ceiling` (at least 1) by calling `probe` with session counts.
///
/// # Errors
///
/// The first error `probe` returns: a count that could not be measured stops the search.
pub(crate) fn find<E>(
    ceiling: u32,
    mut probe: impl FnMut(u32) -> Result<Verdict, E>,
) -> Result<Knee, E> {
    let mut trials = Vec::new();
    let mut play = |sessions: u32| -> Result<bool, E> {
        let verdict = probe(sessions)?;
        let kept = verdict == Verdict::Kept;
        trials.push(Trial { sessions, verdict });
        Ok(kept)
    };
    let mut kept = 0;
    let mut broke_at = None;
    let mut next = 1;
    while broke_at.is_none() {
        if play(next)? {
            kept = next;
            if next >= ceiling {
                break;
            }
            next = next.saturating_mul(2).min(ceiling);
        } else {
            broke_at = Some(next);
        }
    }
    while let Some(high) = broke_at.filter(|high| high - kept > 1) {
        let middle = kept + (high - kept) / 2;
        if play(middle)? {
            kept = middle;
        } else {
            broke_at = Some(middle);
        }
    }
    Ok(Knee {
        kept,
        broke_at,
        trials,
    })
}

#[cfg(test)]
mod tests {
    use std::convert::Infallible;

    use super::*;

    /// A card that keeps every bound up to `capacity` sessions.
    fn card(capacity: u32) -> impl FnMut(u32) -> Result<Verdict, Infallible> {
        move |n| {
            Ok(if n <= capacity {
                Verdict::Kept
            } else {
                Verdict::Broke {
                    reasons: vec![format!("{n} sessions")],
                }
            })
        }
    }

    #[test]
    fn it_finds_the_highest_count_that_holds_for_any_capacity() {
        for capacity in 0..=40 {
            let knee = find(64, card(capacity)).unwrap();
            assert_eq!(knee.kept, capacity, "capacity {capacity}");
            assert_eq!(knee.broke_at, Some(capacity + 1), "capacity {capacity}");
        }
    }

    #[test]
    fn it_plays_about_two_log_n_counts_not_every_count() {
        let knee = find(1024, card(700)).unwrap();
        assert_eq!(knee.kept, 700);
        assert!(knee.trials.len() <= 22, "{} trials", knee.trials.len());
        let mut counts: Vec<u32> = knee.trials.iter().map(|t| t.sessions).collect();
        counts.sort_unstable();
        counts.dedup();
        assert_eq!(counts.len(), knee.trials.len(), "no count is played twice");
    }

    #[test]
    fn a_card_that_holds_the_ceiling_says_so_instead_of_naming_a_knee() {
        let knee = find(10, card(1_000)).unwrap();
        assert_eq!((knee.kept, knee.broke_at), (10, None));
        assert_eq!(knee.trials.last().map(|t| t.sessions), Some(10));
    }

    #[test]
    fn a_count_that_cannot_be_measured_stops_the_search() {
        let mut played = 0;
        let err = find(64, |n| {
            played += 1;
            if n >= 4 {
                Err("runner failed")
            } else {
                Ok(Verdict::Kept)
            }
        });
        assert_eq!(err, Err("runner failed"));
        assert_eq!(played, 3, "1, 2, then 4 fails");
    }
}
