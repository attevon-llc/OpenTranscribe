//! The segment and word clean-up v0.7.0 applies to faster-whisper's output before anything
//! else reads it: `_collect_segments`, `_validate_word_timestamps` and
//! `_interpolate_low_confidence_words` in `v0.6.1:backend/app/transcription/transcriber.py`, with
//! `MAX_WORD_DURATION` from `backend/app/core/pipeline_constants.py`.
//!
//! Per segment, on the file's timeline:
//!
//! 1. the segment is clamped to `[0, audio duration]` and dropped when that leaves it empty;
//! 2. each word is clamped into the segment, and a word left without length gets 10 ms (or up
//!    to the segment end);
//! 3. a word longer than 5 s is cut to 5 s, and a word starting before the previous word's end
//!    is moved to that end (10 ms again if that empties it);
//! 4. runs of words below probability 0.3 share the time between their reliable neighbours
//!    evenly (cross-attention DTW times are unreliable there);
//! 5. the text is stripped.
//!
//! One rule is the engine's, not v0.7.0's: every engine returns words in order with
//! `start < end` (`crate::validate_words`). A window's alignment covers whole seconds, so words
//! can land past the audio; the segment is clamped to the audio and steps 2 and 3 then leave
//! such words reversed (ending before they start) and out of order. They are put at the
//! segment's end with [`crate::calibration::MIN_WORD_S`] each, and no word starts before the one
//! before it.

#[cfg(any(test, feature = "native"))]
use crate::calibration::MIN_WORD_S;
#[cfg(any(test, feature = "native"))]
use crate::types::{Segment, Word};
#[cfg(any(test, feature = "native"))]
use crate::whisper::py_strip;

/// `MAX_WORD_DURATION`: the longest a word may last, seconds.
#[cfg(any(test, feature = "native"))]
pub(crate) const MAX_WORD_DURATION_S: f64 = 5.0;

/// `_LOW_CONFIDENCE_THRESHOLD`: words below this probability are re-timed.
#[cfg(any(test, feature = "native"))]
pub(crate) const LOW_CONFIDENCE: f64 = 0.3;

/// The shortest word v0.7.0 makes, seconds.
#[cfg(any(test, feature = "native"))]
const MIN_V070_WORD_S: f64 = 0.01;

/// `_collect_segments` over segments already on the file's timeline.
#[cfg(any(test, feature = "native"))]
#[must_use]
pub(crate) fn collect_segments(segments: Vec<Segment>, audio_duration_s: f64) -> Vec<Segment> {
    segments
        .into_iter()
        .filter_map(|seg| {
            let start = seg.start_s.max(0.0);
            let end = seg.end_s.min(audio_duration_s);
            if end <= start {
                return None;
            }
            let mut words: Vec<Word> = seg
                .words
                .into_iter()
                .map(|mut w| {
                    w.start_s = w.start_s.max(start);
                    w.end_s = w.end_s.min(end);
                    if w.end_s <= w.start_s {
                        w.end_s = (w.start_s + MIN_V070_WORD_S).min(end);
                    }
                    w
                })
                .collect();
            validate_word_timestamps(&mut words, end);
            interpolate_low_confidence_words(&mut words, start, end);
            keep_in_order(&mut words, end);
            Some(Segment {
                text: py_strip(&seg.text).to_owned(),
                start_s: start,
                end_s: end,
                words,
                avg_logprob: seg.avg_logprob,
                no_speech_prob: seg.no_speech_prob,
            })
        })
        .collect()
}

/// The engine's word rule over v0.7.0's result: a word left starting past the segment end (it
/// ran past the audio, which clamps the segment) starts at the segment end, no word starts
/// before the word before it, and a word without length keeps [`MIN_WORD_S`].
#[cfg(any(test, feature = "native"))]
fn keep_in_order(words: &mut [Word], seg_end: f64) {
    let mut previous = f64::NEG_INFINITY;
    for w in words {
        w.start_s = w.start_s.min(seg_end).max(previous);
        if w.end_s <= w.start_s {
            w.end_s = w.start_s + MIN_WORD_S;
        }
        previous = w.start_s;
    }
}

/// `_validate_word_timestamps`: durations capped at 5 s, then each word starts at or after the
/// previous word's end.
#[cfg(any(test, feature = "native"))]
pub(crate) fn validate_word_timestamps(words: &mut [Word], seg_end: f64) {
    for i in 0..words.len() {
        if words[i].end_s - words[i].start_s > MAX_WORD_DURATION_S {
            words[i].end_s = (words[i].start_s + MAX_WORD_DURATION_S).min(seg_end);
        }
        if i > 0 && words[i].start_s < words[i - 1].end_s {
            words[i].start_s = words[i - 1].end_s;
            if words[i].end_s <= words[i].start_s {
                words[i].end_s = (words[i].start_s + MIN_V070_WORD_S).min(seg_end);
            }
        }
    }
}

/// `_interpolate_low_confidence_words`: each run of words below [`LOW_CONFIDENCE`] is spread
/// evenly between the end of the word before it (or the segment start) and the start of the
/// word after it (or the segment end), when there is room.
#[expect(
    clippy::cast_precision_loss,
    reason = "a run is a handful of words in one segment"
)]
#[cfg(any(test, feature = "native"))]
pub(crate) fn interpolate_low_confidence_words(words: &mut [Word], seg_start: f64, seg_end: f64) {
    let n = words.len();
    let low = |w: &Word| f64::from(w.probability) < LOW_CONFIDENCE;
    let mut i = 0;
    while i < n {
        if !low(&words[i]) {
            i += 1;
            continue;
        }
        let run_start = i;
        while i < n && low(&words[i]) {
            i += 1;
        }
        let run_end = i;
        let left = if run_start > 0 {
            words[run_start - 1].end_s
        } else {
            seg_start
        };
        let right = if run_end < n {
            words[run_end].start_s
        } else {
            seg_end
        };
        if right <= left {
            continue;
        }
        let step = (right - left) / (run_end - run_start) as f64;
        for (k, w) in words[run_start..run_end].iter_mut().enumerate() {
            w.start_s = left + k as f64 * step;
            w.end_s = left + (k + 1) as f64 * step;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn word(text: &str, start_s: f64, end_s: f64, probability: f32) -> Word {
        Word {
            text: text.to_owned(),
            start_s,
            end_s,
            probability,
        }
    }

    fn segment(text: &str, start_s: f64, end_s: f64, words: Vec<Word>) -> Segment {
        Segment {
            text: text.to_owned(),
            start_s,
            end_s,
            words,
            avg_logprob: None,
            no_speech_prob: None,
        }
    }

    fn times(seg: &Segment) -> Vec<(f64, f64)> {
        seg.words.iter().map(|w| (w.start_s, w.end_s)).collect()
    }

    fn assert_times(seg: &Segment, want: &[(f64, f64)]) {
        let got = times(seg);
        assert_eq!(got.len(), want.len(), "{got:?}");
        for (g, w) in got.iter().zip(want) {
            assert!(
                (g.0 - w.0).abs() < 1e-9 && (g.1 - w.1).abs() < 1e-9,
                "{got:?} != {want:?}"
            );
        }
    }

    #[test]
    fn segments_are_clamped_to_the_audio_and_empty_ones_dropped() {
        let out = collect_segments(
            vec![
                segment(" a ", -0.5, 2.0, vec![word(" a", -0.2, 1.0, 0.9)]),
                segment(" late", 12.0, 13.0, vec![]),
                segment(" tail", 9.0, 11.0, vec![word(" tail", 9.5, 10.8, 0.9)]),
            ],
            10.0,
        );
        assert_eq!(out.len(), 2);
        assert_eq!((out[0].start_s, out[0].end_s), (0.0, 2.0));
        assert_eq!(out[0].text, "a");
        assert_eq!(times(&out[0]), vec![(0.0, 1.0)]);
        assert_eq!((out[1].start_s, out[1].end_s), (9.0, 10.0));
        assert_eq!(times(&out[1]), vec![(9.5, 10.0)]);
    }

    #[test]
    fn long_words_are_cut_and_overlaps_moved_after_the_previous_word() {
        let out = collect_segments(
            vec![segment(
                " x y z",
                0.0,
                20.0,
                vec![
                    word(" x", 0.0, 7.0, 0.9),
                    word(" y", 4.0, 8.0, 0.9),
                    word(" z", 8.5, 8.5, 0.9),
                ],
            )],
            30.0,
        );
        assert_times(&out[0], &[(0.0, 5.0), (5.0, 8.0), (8.5, 8.51)]);
    }

    #[test]
    fn a_run_of_unreliable_words_shares_the_gap_between_its_neighbours() {
        let out = collect_segments(
            vec![segment(
                " a b c d",
                0.0,
                10.0,
                vec![
                    word(" a", 1.0, 2.0, 0.9),
                    word(" b", 2.1, 2.2, 0.1),
                    word(" c", 2.3, 2.4, 0.2),
                    word(" d", 5.0, 6.0, 0.9),
                ],
            )],
            10.0,
        );
        assert_eq!(
            times(&out[0]),
            vec![(1.0, 2.0), (2.0, 3.5), (3.5, 5.0), (5.0, 6.0)]
        );
        // At the segment's edges the bounds are the segment's.
        let edge = collect_segments(
            vec![segment(" e", 3.0, 4.0, vec![word(" e", 3.2, 3.3, 0.05)])],
            10.0,
        );
        assert_eq!(times(&edge[0]), vec![(3.0, 4.0)]);
    }

    #[test]
    fn words_past_the_audio_end_stay_in_order_at_the_segment_end() {
        // A window's alignment covers whole seconds, so words can land past the audio; the
        // segment is clamped to the audio and v0.7.0's clamp then leaves them reversed and out
        // of order (seen on a real window's DTW path).
        let out = collect_segments(
            vec![segment(
                " a b c d",
                9.69,
                10.3,
                vec![
                    word(" a", 9.69, 9.97, 0.9),
                    word(" b", 10.19, 10.191, 0.6),
                    word(" c", 10.0, 10.0625, 0.9),
                    word(" d", 10.25, 10.251, 0.5),
                ],
            )],
            10.0,
        );
        assert!(
            crate::validate_words(&out, 10.0).is_ok(),
            "{:?}",
            times(&out[0])
        );
        assert_times(
            &out[0],
            &[
                (9.69, 9.97),
                (10.0, 10.0 + MIN_WORD_S),
                (10.0, 10.0 + MIN_WORD_S),
                (10.0, 10.0 + MIN_WORD_S),
            ],
        );
    }

    #[test]
    fn a_word_past_the_segment_end_keeps_a_millisecond() {
        let out = collect_segments(
            vec![segment(
                " p q",
                0.0,
                2.0,
                vec![word(" p", 1.0, 2.0, 0.9), word(" q", 2.5, 3.0, 0.9)],
            )],
            10.0,
        );
        // v0.7.0 leaves this word ending before it starts (2.5 to 2.0); the engine's word rule
        // puts it at the segment end with a millisecond.
        assert_times(&out[0], &[(1.0, 2.0), (2.0, 2.0 + MIN_WORD_S)]);
        assert!(crate::validate_words(&out, 10.0).is_ok());
    }
}
