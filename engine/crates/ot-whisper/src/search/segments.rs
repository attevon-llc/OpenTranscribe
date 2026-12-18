//! Splitting a window's tokens into segments at timestamp tokens.
//!
//! A port of faster-whisper 1.2.1's `_split_segments_by_timestamps` (`transcribe.py:1024-1101`),
//! which the batched pipeline calls once per window with `seek = 0` (`:119-160`) and the
//! sequential pipeline uses to advance its seek. Times are `f64` computed with Python's
//! operations in Python's order, so they agree to the bit.

/// Seconds per timestamp token (`transcribe.py:721`).
pub(crate) const TIME_PRECISION: f64 = 0.02;
/// Mel frames per timestamp token (`transcribe.py:711`).
pub(crate) const INPUT_STRIDE: i64 = 2;
/// Mel frames per second (`transcribe.py:715-720`: 16 000 / 160).
#[cfg(test)]
pub(crate) const FRAMES_PER_SECOND: i64 = 100;

/// One segment of a window.
#[derive(Debug, Clone, PartialEq)]
pub struct Segment {
    /// Start in seconds, `time_offset` included.
    pub start: f64,
    /// End in seconds.
    pub end: f64,
    /// The segment's tokens, timestamp tokens included.
    pub tokens: Vec<u32>,
}

/// The segments of one window and where decoding would continue.
#[derive(Debug, Clone, PartialEq)]
pub struct Split {
    /// Segments in order.
    pub segments: Vec<Segment>,
    /// The next seek, in mel frames.
    pub seek: i64,
    /// Whether the tokens end with a single timestamp after text, which means no speech
    /// follows the last timestamp.
    pub single_timestamp_ending: bool,
}

/// Where a window sits and how long it is.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct WindowSpan {
    /// Start of the window in seconds.
    pub time_offset: f64,
    /// The window's length in mel frames.
    pub segment_size: i64,
    /// The window's length in seconds.
    pub segment_duration: f64,
    /// The seek the window was decoded at, in mel frames.
    pub seek: i64,
}

impl WindowSpan {
    /// A window of the batched pipeline: `seek = 0` and
    /// `segment_size = ceil(duration) * frames_per_second` (`transcribe.py:127-128`).
    #[cfg(test)]
    #[must_use]
    pub(crate) fn batched(offset: f64, duration: f64) -> Self {
        #[expect(
            clippy::cast_possible_truncation,
            reason = "a window lasts at most 30 s; ceil() is integral, as Python's int"
        )]
        let seconds = duration.ceil() as i64;
        Self {
            time_offset: offset,
            segment_size: seconds * FRAMES_PER_SECOND,
            segment_duration: duration,
            seek: 0,
        }
    }
}

/// Splits `tokens` (a hypothesis, end token excluded) at pairs of consecutive timestamps.
#[must_use]
pub fn split_by_timestamps(tokens: &[u32], timestamp_begin: u32, span: WindowSpan) -> Split {
    let is_ts = |t: u32| t >= timestamp_begin;
    let position = |t: u32| i64::from(t) - i64::from(timestamp_begin);
    #[expect(
        clippy::cast_precision_loss,
        reason = "timestamp positions are below 1 501 and exact in f64"
    )]
    let time = |t: u32| span.time_offset + position(t) as f64 * TIME_PRECISION;
    let single_timestamp_ending =
        matches!(tokens, [.., penultimate, last] if !is_ts(*penultimate) && is_ts(*last));
    let consecutive: Vec<usize> = (1..tokens.len())
        .filter(|i| is_ts(tokens[*i]) && is_ts(tokens[i - 1]))
        .collect();
    let mut segments = Vec::new();
    let mut seek = span.seek;
    if consecutive.is_empty() {
        let mut duration = span.segment_duration;
        if let Some(last) = tokens.iter().rev().find(|t| is_ts(**t))
            && *last != timestamp_begin
        {
            #[expect(clippy::cast_precision_loss, reason = "exact, as above")]
            let seconds = position(*last) as f64 * TIME_PRECISION;
            duration = seconds;
        }
        segments.push(Segment {
            start: span.time_offset,
            end: span.time_offset + duration,
            tokens: tokens.to_vec(),
        });
        seek += span.segment_size;
    } else {
        let mut slices = consecutive;
        if single_timestamp_ending {
            slices.push(tokens.len());
        }
        let mut last_slice = 0;
        for slice in slices {
            let sliced = &tokens[last_slice..slice];
            if let (Some(first), Some(last)) = (sliced.first(), sliced.last()) {
                segments.push(Segment {
                    start: time(*first),
                    end: time(*last),
                    tokens: sliced.to_vec(),
                });
            }
            last_slice = slice;
        }
        if single_timestamp_ending {
            seek += span.segment_size;
        } else if let Some(previous) = last_slice.checked_sub(1).map(|i| tokens[i]) {
            seek += position(previous) * INPUT_STRIDE;
        }
    }
    Split {
        segments,
        seek,
        single_timestamp_ending,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const TS: u32 = 100;

    fn span() -> WindowSpan {
        WindowSpan {
            time_offset: 10.0,
            segment_size: 3000,
            segment_duration: 30.0,
            seek: 500,
        }
    }

    #[test]
    fn pairs_of_timestamps_cut_segments_and_seek_to_the_last_one() {
        // <0.00> a b <1.00><1.00> c <2.00><2.00> d   (unfinished last segment)
        let tokens = [TS, 1, 2, TS + 50, TS + 50, 3, TS + 100, TS + 100, 4];
        let split = split_by_timestamps(&tokens, TS, span());
        let bounds: Vec<(f64, f64)> = split.segments.iter().map(|s| (s.start, s.end)).collect();
        assert_eq!(bounds, [(10.0, 11.0), (11.0, 12.0)]);
        assert_eq!(split.segments[1].tokens, [TS + 50, 3, TS + 100]);
        assert_eq!(split.seek, 500 + 100 * 2);
        assert!(!split.single_timestamp_ending);
    }

    #[test]
    fn a_single_timestamp_ending_closes_the_last_segment_and_seeks_past_the_window() {
        let tokens = [TS, 1, TS + 10, TS + 10, 2, TS + 30];
        let split = split_by_timestamps(&tokens, TS, span());
        assert_eq!(split.segments.len(), 2);
        assert_eq!(split.segments[1].tokens, [TS + 10, 2, TS + 30]);
        assert_eq!(split.seek, 3500);
        assert!(split.single_timestamp_ending);
    }

    #[test]
    fn without_pairs_one_segment_lasts_until_the_last_timestamp() {
        let split = split_by_timestamps(&[TS, 1, 2, TS + 75], TS, span());
        assert_eq!(split.segments.len(), 1);
        assert_eq!(split.segments[0].end, 10.0 + 75.0 * 0.02);
        assert_eq!(split.seek, 3500);
        // No timestamp at all (without_timestamps mode): the whole window.
        let split = split_by_timestamps(&[1, 2, 3], TS, span());
        assert_eq!(split.segments[0].end, 40.0);
    }

    #[test]
    fn batched_windows_round_their_size_up_to_whole_seconds() {
        let span = WindowSpan::batched(3.5, 12.25);
        assert_eq!(span.segment_size, 1300);
        assert_eq!(span.seek, 0);
    }
}
