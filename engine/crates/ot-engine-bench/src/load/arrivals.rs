//! When batch jobs arrive and which recording each one is: a pure function of the seed.
//!
//! The recordings are put in a seed-dependent order with the keyed hash of [`crate::schedule`]
//! (the same one the live plan uses, so the whole run is one seed), and jobs walk that order in
//! a cycle.
//!
//! - Closed loop: client `c`'s `k`-th job is `order[(c + k * clients) % n]`. Which client submits
//!   which job does not depend on who finishes first.
//! - Poisson: the gaps are `-ln(1 - u) / rate` with `u` uniform in `[0, 1)` drawn from the hash,
//!   so a run at a rate is the same list of arrival times every time (inverse-transform sampling
//!   of the exponential distribution).

use serde::Serialize;

use super::corpus::Recording;
use crate::schedule::draw;

/// The recordings in the run's order.
#[derive(Debug, Clone)]
pub struct Order {
    recordings: Vec<Recording>,
}

impl Order {
    /// `recordings` ordered by `seed`; `None` for an empty list.
    #[must_use]
    pub fn new(seed: u64, recordings: &[Recording]) -> Option<Self> {
        if recordings.is_empty() {
            return None;
        }
        let mut order = recordings.to_vec();
        order.sort_by_key(|r| (draw(seed, 0, &format!("batch:{}", r.id)), r.id.clone()));
        Some(Self { recordings: order })
    }

    /// Recording number `position` of the cycle.
    #[must_use]
    pub fn at(&self, position: usize) -> &Recording {
        &self.recordings[position % self.recordings.len()]
    }

    /// Number of distinct recordings.
    #[must_use]
    pub fn len(&self) -> usize {
        self.recordings.len()
    }

    /// There is no recording (never true for an `Order` that [`Order::new`] returned).
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.recordings.is_empty()
    }

    /// The recording client `client` of `clients` submits as its `k`-th job.
    #[must_use]
    pub fn closed_loop(&self, client: u32, clients: u32, k: u64) -> &Recording {
        let position = u64::from(client) + k * u64::from(clients);
        self.at((position % self.recordings.len() as u64) as usize)
    }
}

/// One planned job.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct PlannedJob {
    /// Position in the plan.
    pub index: usize,
    /// Seconds after the run's start the job is submitted (0 for closed loop).
    pub at_s: f64,
    /// The recording's id.
    pub recording: String,
}

/// The arrival times of a Poisson process of `rate_per_s` over `[0, seconds)`, and the recording
/// of each.
#[must_use]
pub fn poisson(seed: u64, order: &Order, rate_per_s: f64, seconds: f64) -> Vec<PlannedJob> {
    let mut jobs = Vec::new();
    let mut at = 0.0_f64;
    for index in 0_usize.. {
        let u = (draw(seed, index, "arrival") >> 11) as f64 / (1_u64 << 53) as f64;
        at += -(1.0 - u).ln() / rate_per_s;
        if at >= seconds {
            break;
        }
        jobs.push(PlannedJob {
            index,
            at_s: at,
            recording: order.at(index).id.clone(),
        });
    }
    jobs
}

/// The first `per_client` jobs of every client of a closed loop, for printing the plan.
#[must_use]
pub fn closed_loop_preview(order: &Order, clients: u32, per_client: u64) -> Vec<Vec<PlannedJob>> {
    (0..clients)
        .map(|c| {
            (0..per_client)
                .map(|k| PlannedJob {
                    index: usize::try_from(k).unwrap_or(usize::MAX),
                    at_s: 0.0,
                    recording: order.closed_loop(c, clients, k).id.clone(),
                })
                .collect()
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use std::path::PathBuf;

    use super::*;

    fn recordings(n: usize) -> Vec<Recording> {
        (0..n)
            .map(|i| Recording {
                id: format!("R{i:02}"),
                path: PathBuf::from(format!("/a/R{i:02}.wav")),
                file_name: format!("R{i:02}.wav"),
                duration_s: Some(1000.0),
            })
            .collect()
    }

    #[test]
    fn the_same_seed_gives_the_same_order_and_another_seed_another() {
        let r = recordings(16);
        let ids = |seed| -> Vec<String> {
            let o = Order::new(seed, &r).unwrap();
            (0..16).map(|i| o.at(i).id.clone()).collect()
        };
        assert_eq!(ids(5), ids(5));
        assert_ne!(ids(5), ids(6));
        let mut sorted = ids(5);
        sorted.sort();
        assert_eq!(sorted, r.iter().map(|x| x.id.clone()).collect::<Vec<_>>());
    }

    #[test]
    fn closed_loop_clients_walk_the_cycle_without_overlapping_before_it_wraps() {
        let o = Order::new(1, &recordings(8)).unwrap();
        let mut seen: Vec<String> = Vec::new();
        for k in 0..2 {
            for c in 0..4 {
                seen.push(o.closed_loop(c, 4, k).id.clone());
            }
        }
        let mut unique = seen.clone();
        unique.sort();
        unique.dedup();
        assert_eq!(unique.len(), 8, "{seen:?}");
        // The same client asks the same question twice.
        assert_eq!(o.closed_loop(2, 4, 3).id, o.closed_loop(2, 4, 3).id);
    }

    #[test]
    fn poisson_arrivals_repeat_for_a_seed_and_average_the_rate() {
        let o = Order::new(9, &recordings(4)).unwrap();
        let a = poisson(9, &o, 2.0, 1000.0);
        assert_eq!(a, poisson(9, &o, 2.0, 1000.0));
        assert_ne!(a, poisson(10, &o, 2.0, 1000.0));
        assert!(a.windows(2).all(|w| w[0].at_s < w[1].at_s));
        assert!(a.iter().all(|j| (0.0..1000.0).contains(&j.at_s)));
        // 2 jobs/s over 1000 s: 2000 +- 5 sigma (sigma = sqrt(2000)).
        let n = a.len() as f64;
        assert!((n - 2000.0).abs() < 5.0 * 2000.0_f64.sqrt(), "{n} arrivals");
    }

    #[test]
    fn an_empty_corpus_has_no_order() {
        assert!(Order::new(1, &[]).is_none());
    }
}
