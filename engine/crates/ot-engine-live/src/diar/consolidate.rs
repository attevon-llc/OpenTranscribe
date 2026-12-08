//! Consolidation: a periodic re-clustering of a session's recent speech that can join two live
//! speakers the online clustering split, announced as `speaker_relabel{from, to}`
//! (`docs/design/v080_live_prior_art_plan.md` section 2.5, C-1; `docs/design/v080_optimization_plan.md`
//! section 6.4, "Periodic consolidation"). Off unless `[live.diar] consolidation` is on; the
//! batch pass at the end of the session replaces the live labels either way.
//!
//! **What it re-clusters.** Every window's placed, long local speakers (the ones that update a
//! centre) already carry a masked embedding in the voiceprint space. They are summed per
//! [`BUCKET_S`] of stream time and per centre, so a pass sees one mean vector per speaker per
//! five seconds of the trailing `span_s`: at most `span_s / 5` rows per speaker. That costs no
//! model call; the design's re-run of the batch pipeline over ten minutes of audio would hold the
//! card for seconds a minute per session.
//!
//! **One pass,** every `every_s` of stream time:
//!
//! 1. The rows of every speaker with at least [`MIN_BUCKETS`] of them are clustered by complete
//!    linkage cut at `min_cosine` (raw cosine), the cross-file speaker clustering of
//!    `ot-cluster`: every pair inside a cluster is at least that similar.
//! 2. A speaker's *home* is the cluster that holds a strict majority of its rows; a speaker with
//!    none takes no part.
//! 3. Speakers sharing a home are one speaker. The survivor is the pinned one (a user-confirmed
//!    identity is never relabelled; with two pinned the group is left alone), else the lowest
//!    number, so numbers keep their order of first appearance.
//! 4. A join `from → to` is proposed only when `from`'s centroid is closer to `to`'s than to the
//!    nearest speaker outside the group by at least `margin` (raw cosine).
//!
//! **Two-flip rule.** A proposal becomes a relabel only when the next pass proposes the same
//! pair; a pair proposed once and not again is forgotten. Speakers are never capped here.

use std::collections::{BTreeMap, BTreeSet};

use ot_cluster::gram::BlockedGram;
use ot_cluster::{Options, Request, cluster_complete};

/// Stream seconds summed into one row of a pass.
pub(super) const BUCKET_S: f64 = 5.0;
/// Rows a speaker needs in the span to take part in a pass.
pub(super) const MIN_BUCKETS: usize = 2;

/// How consolidation runs (`[live.diar]` `consolidation_*` and `relabel_margin`).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ConsolidationSettings {
    /// Stream seconds between two passes.
    pub every_s: f64,
    /// Trailing stream seconds a pass re-clusters.
    pub span_s: f64,
    /// Raw cosine at or above which two rows may share a cluster (complete linkage).
    pub min_cosine: f64,
    /// How much closer, in raw cosine, a joined speaker must be to its survivor than to any
    /// speaker outside the group.
    pub margin: f64,
}

impl ConsolidationSettings {
    /// A pass a minute over the last ten minutes (the design's cadence and span), the batch
    /// speaker clustering's complete-linkage threshold (0.75, `CLUSTER_ASSIGNMENT_THRESHOLD`),
    /// and the design's 0.1 margin.
    #[must_use]
    pub const fn new() -> Self {
        Self {
            every_s: 60.0,
            span_s: 600.0,
            min_cosine: 0.75,
            margin: 0.1,
        }
    }
}

impl Default for ConsolidationSettings {
    fn default() -> Self {
        Self::new()
    }
}

/// One speaker's rows in a pass.
#[derive(Debug, Clone, PartialEq)]
pub(super) struct SpeakerRows {
    /// The generic number.
    pub(super) speaker: u32,
    /// Its bucket means, `dim` floats each.
    pub(super) rows: Vec<Vec<f32>>,
}

/// One session's consolidation state.
#[derive(Debug, Clone)]
pub(super) struct Consolidator {
    settings: ConsolidationSettings,
    /// `(bucket, centre)` -> sum of unit embeddings.
    buckets: BTreeMap<(u64, usize), Vec<f64>>,
    next_pass_s: f64,
    pending: BTreeSet<(u32, u32)>,
    pinned: BTreeSet<u32>,
}

impl Consolidator {
    pub(super) fn new(settings: ConsolidationSettings) -> Self {
        Self {
            settings,
            buckets: BTreeMap::new(),
            next_pass_s: settings.every_s,
            pending: BTreeSet::new(),
            pinned: BTreeSet::new(),
        }
    }

    /// Adds one placed, long local speaker of the window that starts at `start_s`.
    pub(super) fn observe(&mut self, start_s: f64, center: usize, unit: &[f32]) {
        if unit.iter().any(|v| !v.is_finite()) {
            return;
        }
        let bucket = (start_s.max(0.0) / BUCKET_S).floor() as u64;
        let sum = self
            .buckets
            .entry((bucket, center))
            .or_insert_with(|| vec![0.0; unit.len()]);
        for (slot, &v) in sum.iter_mut().zip(unit) {
            *slot += f64::from(v);
        }
    }

    /// The user confirmed an identity for `speaker` (`true`) or cleared it.
    pub(super) fn pin(&mut self, speaker: u32, pinned: bool) {
        if pinned {
            self.pinned.insert(speaker);
        } else {
            self.pinned.remove(&speaker);
        }
    }

    /// Runs a pass when one is due at stream time `now_s` and returns the joins two passes in a
    /// row agreed on, `(from, to)`; `number` maps a centre to its speaker number.
    pub(super) fn tick(
        &mut self,
        now_s: f64,
        number: impl Fn(usize) -> Option<u32>,
    ) -> Vec<(u32, u32)> {
        if now_s < self.next_pass_s {
            return Vec::new();
        }
        while self.next_pass_s <= now_s {
            self.next_pass_s += self.settings.every_s;
        }
        let oldest = ((now_s - self.settings.span_s).max(0.0) / BUCKET_S).floor() as u64;
        self.buckets.retain(|&(bucket, _), _| bucket >= oldest);
        let proposed: BTreeSet<(u32, u32)> =
            propose(&self.rows(&number), &self.pinned, &self.settings)
                .into_iter()
                .collect();
        let agreed: Vec<(u32, u32)> = proposed.intersection(&self.pending).copied().collect();
        self.pending = proposed.difference(&self.pending).copied().collect();
        agreed
    }

    /// One row per speaker per bucket: the centres of one number add up.
    fn rows(&self, number: &impl Fn(usize) -> Option<u32>) -> Vec<SpeakerRows> {
        let mut per: BTreeMap<u32, BTreeMap<u64, Vec<f64>>> = BTreeMap::new();
        for (&(bucket, center), sum) in &self.buckets {
            let Some(speaker) = number(center) else {
                continue;
            };
            let row = per
                .entry(speaker)
                .or_default()
                .entry(bucket)
                .or_insert_with(|| vec![0.0; sum.len()]);
            for (slot, v) in row.iter_mut().zip(sum) {
                *slot += v;
            }
        }
        per.into_iter()
            .map(|(speaker, buckets)| SpeakerRows {
                speaker,
                rows: buckets
                    .into_values()
                    .map(|r| r.into_iter().map(|v| v as f32).collect())
                    .collect(),
            })
            .collect()
    }
}

/// The joins one pass proposes, `(from, to)` ascending (module docs, steps 1 to 4).
#[must_use]
pub(super) fn propose(
    speakers: &[SpeakerRows],
    pinned: &BTreeSet<u32>,
    settings: &ConsolidationSettings,
) -> Vec<(u32, u32)> {
    let eligible: Vec<&SpeakerRows> = speakers
        .iter()
        .filter(|s| s.rows.len() >= MIN_BUCKETS)
        .collect();
    if eligible.len() < 2 {
        return Vec::new();
    }
    let Some(homes) = homes(&eligible, settings.min_cosine) else {
        return Vec::new();
    };
    let centroids: BTreeMap<u32, Vec<f64>> = eligible
        .iter()
        .map(|s| (s.speaker, centroid(&s.rows)))
        .collect();
    let mut groups: BTreeMap<u32, BTreeSet<u32>> = BTreeMap::new();
    for (&speaker, &home) in &homes {
        groups.entry(home).or_default().insert(speaker);
    }
    let mut joins = Vec::new();
    for group in groups.values().filter(|g| g.len() > 1) {
        let pins: Vec<u32> = group
            .iter()
            .copied()
            .filter(|s| pinned.contains(s))
            .collect();
        let to = match pins.as_slice() {
            [] => group.first().copied(),
            [one] => Some(*one),
            _ => None,
        };
        let Some(to) = to else { continue };
        let Some(target) = centroids.get(&to) else {
            continue;
        };
        for &from in group.iter().filter(|&&s| s != to) {
            let Some(own) = centroids.get(&from) else {
                continue;
            };
            let outside = centroids
                .iter()
                .filter(|(s, _)| !group.contains(s))
                .map(|(_, c)| cosine(own, c))
                .fold(f64::NEG_INFINITY, f64::max);
            if cosine(own, target) - outside >= settings.margin {
                joins.push((from, to));
            }
        }
    }
    joins.sort_unstable();
    joins
}

/// Each speaker's home cluster (the one with a strict majority of its rows); `None` when the
/// clustering refuses the rows.
fn homes(speakers: &[&SpeakerRows], min_cosine: f64) -> Option<BTreeMap<u32, u32>> {
    let dim = speakers.first()?.rows.first()?.len();
    let owners: Vec<u32> = speakers
        .iter()
        .flat_map(|s| std::iter::repeat_n(s.speaker, s.rows.len()))
        .collect();
    let vectors: Vec<f32> = speakers
        .iter()
        .flat_map(|s| s.rows.iter().flatten().copied())
        .collect();
    // Row ids in row order: the reply numbers clusters by their smallest id.
    let ids: Vec<Vec<u8>> = (0..owners.len() as u64)
        .map(|i| i.to_be_bytes().to_vec())
        .collect();
    let request = Request {
        ids: &ids,
        vectors: &vectors,
        dim,
        min_raw_cosine: min_cosine,
    };
    let reply = match cluster_complete(&request, &Options::default(), &mut BlockedGram::default()) {
        Ok(r) => r,
        Err(e) => {
            tracing::warn!(error = %e, "live consolidation could not cluster; no relabel this pass");
            return None;
        }
    };
    let mut votes: BTreeMap<u32, BTreeMap<u32, usize>> = BTreeMap::new();
    for (&speaker, &label) in owners.iter().zip(&reply.labels) {
        *votes.entry(speaker).or_default().entry(label).or_default() += 1;
    }
    Some(
        votes
            .into_iter()
            .filter_map(|(speaker, counts)| {
                let total: usize = counts.values().sum();
                let (&home, &n) = counts.iter().max_by_key(|&(_, &n)| n)?;
                (2 * n > total).then_some((speaker, home))
            })
            .collect(),
    )
}

/// The mean direction of `rows`, f64.
fn centroid(rows: &[Vec<f32>]) -> Vec<f64> {
    let dim = rows.first().map_or(0, Vec::len);
    let mut sum = vec![0.0_f64; dim];
    for row in rows {
        let norm = row
            .iter()
            .map(|&v| f64::from(v) * f64::from(v))
            .sum::<f64>()
            .sqrt();
        if norm > 0.0 && norm.is_finite() {
            for (slot, &v) in sum.iter_mut().zip(row) {
                *slot += f64::from(v) / norm;
            }
        }
    }
    sum
}

/// Raw cosine of two vectors; 0 when either has no direction.
fn cosine(a: &[f64], b: &[f64]) -> f64 {
    let (mut dot, mut aa, mut bb) = (0.0, 0.0, 0.0);
    for (x, y) in a.iter().zip(b) {
        dot += x * y;
        aa += x * x;
        bb += y * y;
    }
    let denom = (aa * bb).sqrt();
    if denom > 0.0 { dot / denom } else { 0.0 }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A unit vector in the plane of axes 0 and 1, `deg` degrees from axis 0, in 4 dimensions.
    fn at(deg: f64) -> Vec<f32> {
        let r = deg.to_radians();
        vec![r.cos() as f32, r.sin() as f32, 0.0, 0.0]
    }

    fn axis(i: usize) -> Vec<f32> {
        let mut v = vec![0.0; 4];
        v[i] = 1.0;
        v
    }

    fn speaker(speaker: u32, rows: &[Vec<f32>]) -> SpeakerRows {
        SpeakerRows {
            speaker,
            rows: rows.to_vec(),
        }
    }

    fn settings(min_cosine: f64, margin: f64) -> ConsolidationSettings {
        ConsolidationSettings {
            every_s: 10.0,
            span_s: 600.0,
            min_cosine,
            margin,
        }
    }

    #[test]
    fn a_speaker_split_in_two_joins_the_lower_number() {
        let rows = [
            speaker(1, &[at(0.0), at(5.0)]),
            speaker(2, &[axis(2), axis(2)]),
            speaker(3, &[at(10.0), at(2.0)]),
        ];
        assert_eq!(
            propose(&rows, &BTreeSet::new(), &settings(0.9, 0.1)),
            vec![(3, 1)]
        );
    }

    #[test]
    fn a_pinned_speaker_is_never_relabelled_and_two_pins_block_the_group() {
        let rows = [
            speaker(1, &[at(0.0), at(5.0)]),
            speaker(2, &[at(10.0), at(2.0)]),
            speaker(3, &[axis(2), axis(2)]),
        ];
        let s = settings(0.9, 0.1);
        assert_eq!(propose(&rows, &BTreeSet::from([2]), &s), vec![(1, 2)]);
        assert!(propose(&rows, &BTreeSet::from([1, 2]), &s).is_empty());
    }

    #[test]
    fn a_join_needs_the_margin_over_the_nearest_speaker_outside_the_group() {
        // 1 and 2 are 20 degrees apart (cos 0.940) and cluster at 0.9; 3 is 30 degrees from 2
        // (cos 0.866), outside: the margin of 2 -> 1 is 0.074.
        let rows = [
            speaker(1, &[at(0.0), at(0.0)]),
            speaker(2, &[at(20.0), at(20.0)]),
            speaker(3, &[at(50.0), at(50.0)]),
        ];
        assert_eq!(
            propose(&rows, &BTreeSet::new(), &settings(0.9, 0.05)),
            vec![(2, 1)]
        );
        assert!(propose(&rows, &BTreeSet::new(), &settings(0.9, 0.1)).is_empty());
    }

    #[test]
    fn a_speaker_without_a_majority_home_or_with_too_few_rows_takes_no_part() {
        let rows = [
            speaker(1, &[at(0.0), at(0.0)]),
            // One row with speaker 1, one far away: no strict majority.
            speaker(2, &[at(0.0), axis(2)]),
            // A single row.
            speaker(3, &[at(1.0)]),
        ];
        assert!(propose(&rows, &BTreeSet::new(), &settings(0.9, 0.1)).is_empty());
    }

    #[test]
    fn any_number_of_speakers_is_consolidated_with_no_cap() {
        // Forty distinct speakers (axes of a 40-d space), and speaker 41 a copy of speaker 7.
        let unit = |i: usize| {
            let mut v = vec![0.0_f32; 40];
            v[i] = 1.0;
            v
        };
        let mut rows: Vec<SpeakerRows> = (0..40)
            .map(|i| speaker(i as u32 + 1, &[unit(i), unit(i)]))
            .collect();
        rows.push(speaker(41, &[unit(6), unit(6)]));
        assert_eq!(
            propose(&rows, &BTreeSet::new(), &settings(0.9, 0.1)),
            vec![(41, 7)]
        );
    }

    /// Feeds speaker centres 0 and 1 (both near axis 0) and centre 2 (axis 2) one row each per
    /// bucket up to stream time `until`.
    fn feed(c: &mut Consolidator, from: f64, until: f64) {
        let mut t = from;
        while t < until {
            c.observe(t, 0, &at(0.0));
            c.observe(t, 1, &at(4.0));
            c.observe(t, 2, &axis(2));
            t += BUCKET_S;
        }
    }

    fn number(center: usize) -> Option<u32> {
        u32::try_from(center + 1).ok()
    }

    #[test]
    fn a_relabel_waits_for_a_second_pass_that_agrees() {
        let mut c = Consolidator::new(settings(0.9, 0.1));
        feed(&mut c, 0.0, 10.0);
        assert!(c.tick(9.0, number).is_empty(), "no pass before every_s");
        assert!(
            c.tick(10.0, number).is_empty(),
            "the first pass only proposes"
        );
        feed(&mut c, 10.0, 20.0);
        assert!(c.tick(15.0, number).is_empty(), "no pass between passes");
        assert_eq!(c.tick(20.0, number), vec![(2, 1)], "the second agrees");
        assert!(c.tick(30.0, number).is_empty(), "a join is announced once");
    }

    #[test]
    fn a_proposal_the_next_pass_does_not_repeat_is_forgotten() {
        let mut c = Consolidator::new(settings(0.9, 0.1));
        feed(&mut c, 0.0, 10.0);
        assert!(c.tick(10.0, number).is_empty());
        // The user confirms speaker 2 before the second pass: it may not be relabelled, so the
        // second pass proposes 1 -> 2 instead, which a third pass must confirm.
        c.pin(2, true);
        assert!(c.tick(20.0, number).is_empty());
        assert_eq!(c.tick(30.0, number), vec![(1, 2)]);
    }

    #[test]
    fn rows_older_than_the_span_are_dropped() {
        let mut c = Consolidator::new(ConsolidationSettings {
            span_s: 20.0,
            ..settings(0.9, 0.1)
        });
        feed(&mut c, 0.0, 10.0);
        assert!(c.tick(10.0, number).is_empty());
        // At 40 s the span starts at 20 s: the only rows were at 0 and 5 s.
        assert!(c.tick(40.0, number).is_empty());
        assert!(c.buckets.is_empty());
    }
}
