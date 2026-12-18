//! Resegmentation at speaker changes and merging of consecutive same-speaker segments, then the
//! one entry point that runs them with the boundary smoother.

use std::collections::HashSet;

use crate::smooth::{SmoothingConfig, smooth_word_speakers};
use crate::text::py_strip;
use crate::types::{Segment, Word};

/// Longest a merged segment may grow, in seconds, so a single-speaker transcript is not collapsed
/// into one segment.
pub(crate) const MAX_MERGED_DURATION_S: f64 = 30.0;

/// Splits each segment at speaker changes among its words so every piece has one speaker.
///
/// A segment without words, or whose words agree, passes through; when its words agree the words
/// decide the segment's speaker (an overlap label can name a speaker who says none of its words).
/// Pieces whose text is blank are dropped.
#[must_use]
pub fn resegment_by_speaker(segments: Vec<Segment>) -> Vec<Segment> {
    let mut result = Vec::with_capacity(segments.len());
    for mut segment in segments {
        let speakers: HashSet<&str> = segment
            .words
            .iter()
            .filter_map(|w| w.speaker.as_deref())
            .collect();
        if segment.words.is_empty() || speakers.len() <= 1 {
            let only = speakers
                .iter()
                .next()
                .copied()
                .unwrap_or_default()
                .to_owned();
            if !only.is_empty() && segment.speaker.as_deref() != Some(only.as_str()) {
                segment.speaker = Some(only);
            }
            result.push(segment);
            continue;
        }
        result.extend(
            speaker_groups(std::mem::take(&mut segment.words))
                .into_iter()
                .filter_map(piece_of),
        );
    }
    result
}

/// Consecutive words with the same speaker label (an absent label equals another absent one).
fn speaker_groups(words: Vec<Word>) -> Vec<Vec<Word>> {
    let mut groups: Vec<Vec<Word>> = Vec::new();
    for word in words {
        match groups.last_mut() {
            Some(group)
                if group
                    .last()
                    .is_some_and(|prev| prev.speaker == word.speaker) =>
            {
                group.push(word);
            }
            _ => groups.push(vec![word]),
        }
    }
    groups
}

/// A segment of one speaker's words; `None` when their text is blank.
fn piece_of(group: Vec<Word>) -> Option<Segment> {
    let joined: String = group.iter().map(|w| w.text.as_str()).collect();
    let text = py_strip(&joined);
    if text.is_empty() {
        return None;
    }
    Some(Segment {
        text: text.to_owned(),
        start: group.first()?.start,
        end: group.last()?.end,
        speaker: group.first()?.speaker.clone(),
        words: group,
    })
}

/// Merges adjacent segments of the same speaker while the merged one is shorter than
/// `max_duration` seconds.
#[must_use]
pub(crate) fn merge_consecutive_segments(
    segments: Vec<Segment>,
    max_duration: f64,
) -> Vec<Segment> {
    let mut result: Vec<Segment> = Vec::with_capacity(segments.len());
    for segment in segments {
        match result.last_mut() {
            Some(current) if can_merge(current, &segment, max_duration) => {
                current.end = segment.end;
                current.text = format!("{} {}", current.text, segment.text);
                current.words.extend(segment.words);
            }
            _ => result.push(segment),
        }
    }
    result
}

fn can_merge(current: &Segment, next: &Segment, max_duration: f64) -> bool {
    let same_speaker =
        next.speaker.as_deref().is_some_and(|s| !s.is_empty()) && next.speaker == current.speaker;
    same_speaker && current.end - current.start < max_duration
}

/// The one post-diarization step: boundary smoothing (when `smoothing` is given and enabled),
/// then resegmentation at speaker changes, then merging.
#[must_use]
pub fn finalize_segments(
    mut segments: Vec<Segment>,
    smoothing: Option<&SmoothingConfig>,
) -> Vec<Segment> {
    if let Some(cfg) = smoothing.filter(|c| c.enabled) {
        smooth_word_speakers(&mut segments, cfg);
    }
    merge_consecutive_segments(resegment_by_speaker(segments), MAX_MERGED_DURATION_S)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn word(text: &str, start: f64, end: f64, speaker: &str) -> Word {
        let mut w = Word::new(text, start, end, 1.0);
        w.speaker = Some(speaker.to_owned());
        w
    }

    #[test]
    fn a_segment_splits_where_its_words_change_speaker() {
        let segment = Segment::new(
            "x y z",
            0.0,
            3.0,
            vec![
                word(" x", 0.0, 1.0, "A"),
                word(" y", 1.0, 2.0, "B"),
                word(" z", 2.0, 3.0, "B"),
            ],
        );
        let out = resegment_by_speaker(vec![segment]);
        let got: Vec<_> = out
            .iter()
            .map(|s| (s.text.as_str(), s.speaker.as_deref()))
            .collect();
        assert_eq!(got, [("x", Some("A")), ("y z", Some("B"))]);
    }

    #[test]
    fn words_that_agree_decide_the_segment_speaker() {
        let mut segment = Segment::new("x", 0.0, 1.0, vec![word(" x", 0.0, 1.0, "B")]);
        segment.speaker = Some("A".to_owned());
        assert_eq!(
            resegment_by_speaker(vec![segment])[0].speaker.as_deref(),
            Some("B")
        );
    }

    #[test]
    fn merging_stops_once_the_merged_segment_reaches_the_cap() {
        let seg = |start: f64| {
            let mut s = Segment::new("t", start, start + 20.0, Vec::new());
            s.speaker = Some("A".to_owned());
            s
        };
        let merged = merge_consecutive_segments(vec![seg(0.0), seg(20.0), seg(40.0)], 30.0);
        let spans: Vec<_> = merged.iter().map(|s| (s.start, s.end)).collect();
        assert_eq!(spans, [(0.0, 40.0), (40.0, 60.0)]);
        assert_eq!(merged[0].text, "t t");
    }

    #[test]
    fn segments_without_a_speaker_are_never_merged() {
        let seg = |start: f64| Segment::new("t", start, start + 1.0, Vec::new());
        assert_eq!(
            merge_consecutive_segments(vec![seg(0.0), seg(1.0)], 30.0).len(),
            2
        );
    }
}
