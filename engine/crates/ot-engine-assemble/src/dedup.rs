//! Duplicate and overlapping segment removal.
//!
//! The transcriber can return both coarse VAD-chunked segments and their fine sentence
//! subsegments. Three passes remove the duplicates, in this order and on the same data as the
//! Python `deduplicate_segments`: segments covered by finer ones, exact text repeats close in
//! time, and time-overlapping segments with similar text.

use std::collections::HashSet;

use crate::text::{py_len, py_split_whitespace, py_strip};
use crate::types::Segment;

/// Fraction of a segment's duration the finer segments must cover for it to go.
const OVERLAP_THRESHOLD: f64 = 0.6;
/// Slack, in seconds, when deciding that a segment lies inside another.
const CONTAINMENT_SLACK_S: f64 = 0.05;
/// A contained segment must be shorter than this fraction of its container.
const CONTAINED_MAX_FRACTION: f64 = 0.95;
/// Segments shorter than this are fine-grained already and never removed as coarse.
const MIN_COARSE_DURATION_S: f64 = 0.5;
/// Two identically worded segments further apart than this are a genuine repetition ("Yeah.").
const EXACT_DUPLICATE_MAX_GAP_S: f64 = 2.0;
/// Word-set overlap at which two time-overlapping segments count as one utterance.
const SIMILAR_WORD_OVERLAP: f64 = 0.5;

/// Times of the segments in sorted order; the keep mask is separate.
struct Timeline {
    starts: Vec<f64>,
    ends: Vec<f64>,
    durations: Vec<f64>,
}

/// Removes duplicate and overlapping segments and returns the rest sorted by start.
///
/// Segments are ordered by start, longest first within a start (a stable sort, so equal keys keep
/// their input order), then the three passes mark segments for removal. Times must be finite; the
/// order of NaN is unspecified but nothing panics.
#[must_use]
pub fn deduplicate_segments(segments: Vec<Segment>) -> Vec<Segment> {
    if segments.len() <= 1 {
        return segments;
    }
    let n = segments.len();
    let mut order: Vec<usize> = (0..n).collect();
    // `+ 0.0` turns -0.0 into 0.0, so a zero-length segment ties as it does under numpy.
    order.sort_by(|&a, &b| {
        let by_start = (segments[a].start + 0.0).total_cmp(&(segments[b].start + 0.0));
        let longest_first = (-(segments[a].end - segments[a].start) + 0.0)
            .total_cmp(&(-(segments[b].end - segments[b].start) + 0.0));
        by_start.then(longest_first)
    });
    let mut sorted: Vec<Option<Segment>> = segments.into_iter().map(Some).collect();
    let sorted: Vec<Segment> = order.iter().filter_map(|&i| sorted[i].take()).collect();

    let timeline = Timeline {
        starts: sorted.iter().map(|s| s.start).collect(),
        ends: sorted.iter().map(|s| s.end).collect(),
        durations: sorted.iter().map(|s| s.end - s.start).collect(),
    };
    let mut keep = vec![true; n];
    remove_contained(&timeline, &mut keep);
    remove_exact_duplicates(&sorted, &timeline, &mut keep);
    remove_similar_overlapping(&sorted, &timeline, &mut keep);

    let mut result: Vec<Segment> = sorted
        .into_iter()
        .zip(keep)
        .filter_map(|(segment, kept)| kept.then_some(segment))
        .collect();
    result.sort_by(|a, b| (a.start + 0.0).total_cmp(&(b.start + 0.0)));
    result
}

/// Pass 1: a coarse segment goes when the shorter segments inside it cover enough of it.
///
/// Coverage counts every segment of the original membership, not only those still kept, so the
/// result does not depend on the order the loop visits them.
fn remove_contained(t: &Timeline, keep: &mut [bool]) {
    let n = t.starts.len();
    for (i, kept) in keep.iter_mut().enumerate() {
        if !*kept || t.durations[i] < MIN_COARSE_DURATION_S {
            continue;
        }
        let (start, end, duration) = (t.starts[i], t.ends[i], t.durations[i]);
        let mut inside: Vec<(f64, f64)> = (0..n)
            .filter(|&j| {
                j != i
                    && t.starts[j] >= start - CONTAINMENT_SLACK_S
                    && t.ends[j] <= end + CONTAINMENT_SLACK_S
                    && t.durations[j] < duration * CONTAINED_MAX_FRACTION
            })
            .map(|j| (t.starts[j], t.ends[j]))
            .collect();
        if inside.is_empty() {
            continue;
        }
        inside.sort_by(|a, b| a.0.total_cmp(&b.0));
        if coverage(&inside, start, end) >= OVERLAP_THRESHOLD {
            *kept = false;
        }
    }
}

/// The fraction of `[target_start, target_end]` covered by the union of `intervals`, which are
/// sorted by start.
fn coverage(intervals: &[(f64, f64)], target_start: f64, target_end: f64) -> f64 {
    let target = target_end - target_start;
    if target <= 0.0 {
        return 1.0;
    }
    let mut clipped = intervals
        .iter()
        .map(|&(s, e)| (s.max(target_start), e.min(target_end)))
        .filter(|&(s, e)| s < e);
    let Some((mut merge_start, mut merge_end)) = clipped.next() else {
        return 0.0;
    };
    let mut covered = 0.0;
    for (s, e) in clipped {
        if s <= merge_end {
            merge_end = merge_end.max(e);
        } else {
            covered += merge_end - merge_start;
            merge_start = s;
            merge_end = e;
        }
    }
    covered += merge_end - merge_start;
    covered / target
}

/// Pass 2: of two kept segments with the same text no more than two seconds apart, the shorter
/// one stays (the later one on a tie).
fn remove_exact_duplicates(sorted: &[Segment], t: &Timeline, keep: &mut [bool]) {
    let kept: Vec<usize> = (0..keep.len()).filter(|&i| keep[i]).collect();
    let texts: Vec<&str> = sorted.iter().map(|s| py_strip(&s.text)).collect();
    for (idx, &i) in kept.iter().enumerate().skip(1) {
        if !keep[i] {
            continue;
        }
        for &j in &kept[..idx] {
            if !keep[j] || texts[i] != texts[j] {
                continue;
            }
            // Negative when the two overlap in time; positive is the silent gap between them.
            let gap = t.starts[i].max(t.starts[j]) - t.ends[i].min(t.ends[j]);
            if gap > EXACT_DUPLICATE_MAX_GAP_S {
                continue;
            }
            if t.durations[i] >= t.durations[j] {
                keep[i] = false;
                break;
            }
            keep[j] = false;
        }
    }
}

/// Pass 3: of two kept segments that overlap in time and share half their words, the one with
/// more text stays (the earlier one on a tie in length).
fn remove_similar_overlapping(sorted: &[Segment], t: &Timeline, keep: &mut [bool]) {
    let kept: Vec<usize> = (0..keep.len()).filter(|&i| keep[i]).collect();
    let word_sets: Vec<HashSet<String>> = sorted
        .iter()
        .map(|s| {
            py_split_whitespace(&s.text.to_lowercase())
                .map(str::to_owned)
                .collect()
        })
        .collect();
    for (idx, &i) in kept.iter().enumerate().skip(1) {
        if !keep[i] {
            continue;
        }
        for &j in &kept[..idx] {
            if !keep[j] {
                continue;
            }
            let overlap = t.ends[j].min(t.ends[i]) - t.starts[j].max(t.starts[i]);
            if overlap <= 0.0 {
                continue;
            }
            let (words_i, words_j) = (&word_sets[i], &word_sets[j]);
            if words_i.is_empty() || words_j.is_empty() {
                continue;
            }
            let shared = words_i.intersection(words_j).count();
            let union = words_i.len() + words_j.len() - shared;
            if shared as f64 / union.max(1) as f64 >= SIMILAR_WORD_OVERLAP {
                if py_len(&sorted[i].text) >= py_len(&sorted[j].text) {
                    keep[j] = false;
                } else {
                    keep[i] = false;
                    break;
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn seg(text: &str, start: f64, end: f64) -> Segment {
        Segment::new(text, start, end, Vec::new())
    }

    #[test]
    fn coverage_merges_overlapping_intervals_and_clips_to_the_target() {
        let c = coverage(&[(-1.0, 2.0), (1.0, 3.0), (6.0, 20.0)], 0.0, 10.0);
        assert!((c - 0.7).abs() < 1e-12, "{c}");
    }

    #[test]
    fn a_degenerate_target_counts_as_covered() {
        assert!((coverage(&[], 5.0, 5.0) - 1.0).abs() < f64::EPSILON);
    }

    #[test]
    fn a_single_segment_comes_back_untouched() {
        let one = vec![seg("only", 1.0, 2.0)];
        assert_eq!(deduplicate_segments(one.clone()), one);
    }

    #[test]
    fn a_repeat_beyond_the_gap_is_real_speech() {
        let kept = deduplicate_segments(vec![seg("Yeah.", 1.0, 1.6), seg("Yeah.", 9.0, 9.6)]);
        assert_eq!(kept.len(), 2);
    }
}
