//! The embedding-drift window list (`ot-embed-windows/v1`).
//!
//! The 134 AMI windows behind issue #571 are not recoverable from the repo (the equivalence test
//! kept only 6 frozen vectors), so the list is generated deterministically from the reference
//! RTTMs of the AMI test split and committed: every turn of at least [`MIN_TURN_S`] seconds that
//! no other speaker overlaps, taken at an even stride across the sorted list, each clipped to
//! [`MAX_WINDOW_S`] seconds. No random numbers are involved, so the same inputs give the same list.

use serde::{Deserialize, Serialize};
use spike_common::rttm::Turn;

/// Schema tag of a window list.
pub const WINDOWS_SCHEMA: &str = "ot-embed-windows/v1";

/// Shortest turn that becomes a window.
pub const MIN_TURN_S: f64 = 3.0;

/// Longest window taken from a turn.
pub const MAX_WINDOW_S: f64 = 30.0;

/// One single-speaker window.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Window {
    /// Stable id: `<recording>_<ordinal>`.
    pub id: String,
    /// Corpus recording id.
    pub recording_id: String,
    /// WAV path relative to the audio directory.
    pub wav: String,
    /// Reference speaker label (global across AMI meetings).
    pub speaker: String,
    /// Window start in seconds.
    pub start_s: f64,
    /// Window end in seconds.
    pub end_s: f64,
}

/// A committed window list.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct WindowList {
    /// Always [`WINDOWS_SCHEMA`].
    pub schema: String,
    /// How the list was built, in words.
    pub rule: String,
    /// The windows.
    pub windows: Vec<Window>,
}

/// One recording's reference turns.
#[derive(Debug)]
pub struct RecordingTurns<'a> {
    /// Corpus recording id.
    pub recording_id: &'a str,
    /// WAV path relative to the audio directory.
    pub wav: &'a str,
    /// Reference turns.
    pub turns: &'a [Turn],
}

/// Turns of at least `min_len_s` seconds that no turn of another speaker overlaps.
#[must_use]
pub fn clean_turns(turns: &[Turn], min_len_s: f64) -> Vec<&Turn> {
    let mut by_start: Vec<&Turn> = turns.iter().collect();
    by_start.sort_by(|a, b| {
        a.start
            .total_cmp(&b.start)
            .then_with(|| a.speaker.cmp(&b.speaker))
    });
    by_start
        .iter()
        .copied()
        .filter(|turn| turn.duration() >= min_len_s)
        .filter(|turn| {
            !turns.iter().any(|other| {
                other.speaker != turn.speaker && other.start < turn.end && other.end > turn.start
            })
        })
        .collect()
}

/// Pick `count` items at an even stride (all of them when there are fewer).
#[must_use]
pub fn even_stride<T: Clone>(items: &[T], count: usize) -> Vec<T> {
    if count == 0 || items.is_empty() {
        return Vec::new();
    }
    if items.len() <= count {
        return items.to_vec();
    }
    (0..count)
        .map(|i| items[i * items.len() / count].clone())
        .collect()
}

/// A calibration window: a speaker and its time span.
#[derive(Debug, Clone, PartialEq)]
pub struct SpeakerWindow {
    /// Speaker label.
    pub speaker: String,
    /// Window start in seconds.
    pub start: f64,
    /// Window end in seconds.
    pub end: f64,
}

/// Up to `per_speaker` windows of exactly `len_s` seconds per speaker, each centred in a clean
/// turn of at least `len_s` seconds, taken at an even stride through the speaker's turns in time
/// order. Speakers come out in label order.
#[must_use]
pub fn speaker_windows(turns: &[Turn], len_s: f64, per_speaker: usize) -> Vec<SpeakerWindow> {
    let clean = clean_turns(turns, len_s);
    let mut speakers: Vec<&str> = clean.iter().map(|t| t.speaker.as_str()).collect();
    speakers.sort_unstable();
    speakers.dedup();
    speakers
        .into_iter()
        .flat_map(|speaker| {
            let own: Vec<&&Turn> = clean.iter().filter(|t| t.speaker == speaker).collect();
            even_stride(&own, per_speaker).into_iter().map(move |turn| {
                let start = turn.start + (turn.duration() - len_s) / 2.0;
                SpeakerWindow {
                    speaker: speaker.to_owned(),
                    start,
                    end: start + len_s,
                }
            })
        })
        .collect()
}

/// Build the list from every recording's reference turns.
#[must_use]
pub fn build(recordings: &[RecordingTurns<'_>], count: usize) -> WindowList {
    let candidates: Vec<(usize, &Turn)> = recordings
        .iter()
        .enumerate()
        .flat_map(|(index, rec)| {
            clean_turns(rec.turns, MIN_TURN_S)
                .into_iter()
                .map(move |t| (index, t))
        })
        .collect();
    let mut ordinals = vec![0_usize; recordings.len()];
    let windows = even_stride(&candidates, count)
        .into_iter()
        .map(|(index, turn)| {
            let rec = &recordings[index];
            ordinals[index] += 1;
            Window {
                id: format!("{}_{:03}", rec.recording_id, ordinals[index]),
                recording_id: rec.recording_id.to_owned(),
                wav: rec.wav.to_owned(),
                speaker: turn.speaker.clone(),
                start_s: turn.start,
                end_s: turn.start + turn.duration().min(MAX_WINDOW_S),
            }
        })
        .collect();
    WindowList {
        schema: WINDOWS_SCHEMA.to_owned(),
        rule: format!(
            "reference turns >= {MIN_TURN_S} s with no overlapping other speaker, taken at an even \
             stride across recordings in manifest order, clipped to {MAX_WINDOW_S} s"
        ),
        windows,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn turn(start: f64, end: f64, speaker: &str) -> Turn {
        Turn {
            start,
            end,
            speaker: speaker.to_owned(),
        }
    }

    #[test]
    fn overlapped_and_short_turns_are_dropped() {
        let turns = [
            turn(0.0, 5.0, "A"),   // overlapped by B below
            turn(4.0, 9.0, "B"),   // overlapped by A
            turn(10.0, 12.0, "A"), // too short
            turn(20.0, 26.0, "A"), // clean
            turn(26.0, 31.0, "B"), // clean: touches but does not overlap
        ];
        let clean = clean_turns(&turns, 3.0);
        assert_eq!(
            clean.iter().map(|t| t.start).collect::<Vec<_>>(),
            vec![20.0, 26.0]
        );
    }

    #[test]
    fn stride_is_even_and_deterministic() {
        let items: Vec<u32> = (0..10).collect();
        assert_eq!(even_stride(&items, 5), vec![0, 2, 4, 6, 8]);
        assert_eq!(even_stride(&items, 20), items);
        assert!(even_stride(&items, 0).is_empty());
    }

    #[test]
    fn built_windows_are_clipped_numbered_per_recording_and_repeatable() {
        let long = [turn(0.0, 100.0, "A"), turn(200.0, 204.0, "B")];
        let other = [turn(1.0, 5.0, "C")];
        let recordings = [
            RecordingTurns {
                recording_id: "R1",
                wav: "r1.wav",
                turns: &long,
            },
            RecordingTurns {
                recording_id: "R2",
                wav: "r2.wav",
                turns: &other,
            },
        ];
        let list = build(&recordings, 10);
        assert_eq!(list.windows.len(), 3);
        assert_eq!(list.windows[0].id, "R1_001");
        assert!((list.windows[0].end_s - 30.0).abs() < 1e-9);
        assert_eq!(list.windows[1].id, "R1_002");
        assert_eq!(list.windows[2].id, "R2_001");
        assert_eq!(list, build(&recordings, 10));
    }

    #[test]
    fn calibration_windows_are_centred_strided_and_per_speaker() {
        let turns = [
            turn(0.0, 10.0, "B"),
            turn(20.0, 26.0, "A"),
            turn(30.0, 34.0, "A"),
            turn(40.0, 48.0, "A"),
            turn(50.0, 52.0, "A"), // too short for 3 s
        ];
        let windows = speaker_windows(&turns, 3.0, 2);
        let a: Vec<(f64, f64)> = windows
            .iter()
            .filter(|w| w.speaker == "A")
            .map(|w| (w.start, w.end))
            .collect();
        // A's clean turns >= 3 s: 20-26, 30-34, 40-48; stride 2 of 3 picks index 0 and 1
        assert_eq!(a, vec![(21.5, 24.5), (30.5, 33.5)]);
        assert_eq!(windows.iter().filter(|w| w.speaker == "B").count(), 1);
        assert_eq!(windows[0].speaker, "A");
    }
}
