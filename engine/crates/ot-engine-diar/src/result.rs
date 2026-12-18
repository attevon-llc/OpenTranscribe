//! Mapping a speakrs result onto the engine's [`Diarization`], and the overlap regions.
//!
//! Two facts from the speakrs 0.8.1 source shape this file:
//! F11, `speaker_centroids()` returns L2-normalised vectors and **may omit a label**, so
//! centroids are keyed by label and never by position; and the old client's dense "row `i` is
//! `SPEAKER_{i:02d}`" form is built only at the compat edge (`dense_centroid_rows`).

#[cfg(any(test, feature = "test-support", feature = "backend"))]
use crate::error::DiarError;
#[cfg(any(test, feature = "test-support", feature = "backend"))]
use crate::types::SpeakerLabel;
#[cfg(any(test, feature = "test-support", feature = "backend"))]
use crate::types::Vector;
#[cfg(any(test, feature = "test-support", feature = "backend"))]
use crate::types::{Centroid, DiarOptions, DiarTimings, Diarization, EMBEDDING_DIM};
use crate::types::{OverlapInfo, Region, Turn};

/// A turn as the backend reports it.
#[cfg(any(test, feature = "test-support", feature = "backend"))]
#[derive(Debug, Clone, PartialEq)]
pub(crate) struct RawTurn {
    /// Start, seconds.
    pub start: f64,
    /// End, seconds.
    pub end: f64,
    /// The label, `SPEAKER_NN`.
    pub speaker: String,
}

/// A centroid as the backend reports it.
#[cfg(any(test, feature = "test-support", feature = "backend"))]
#[derive(Debug, Clone, PartialEq)]
pub(crate) struct RawCentroid {
    /// The label, `SPEAKER_NN`.
    pub label: String,
    /// The embedding, L2-normalised.
    pub embedding: Vec<f32>,
    /// Chunk embeddings averaged into it.
    pub chunk_count: usize,
    /// Speech of this speaker, seconds.
    pub speech_seconds: f64,
}

/// What a backend returns for one recording, before the engine's mapping.
#[cfg(any(test, feature = "test-support", feature = "backend"))]
#[derive(Debug, Clone, Default, PartialEq)]
pub(crate) struct RawDiarization {
    /// Turns where speakers may overlap.
    pub segments: Vec<RawTurn>,
    /// Turns with no overlap.
    pub exclusive_segments: Vec<RawTurn>,
    /// Centroids; computed by the backend only when asked.
    pub centroids: Vec<RawCentroid>,
    /// The RTTM text.
    pub rttm: String,
}

#[cfg(any(test, feature = "test-support", feature = "backend"))]
fn turns(raw: Vec<RawTurn>) -> Vec<Turn> {
    raw.into_iter()
        .map(|t| Turn {
            start: t.start,
            end: t.end,
            speaker: SpeakerLabel::new(t.speaker),
        })
        .collect()
}

#[cfg(any(test, feature = "test-support", feature = "backend"))]
fn centroid(raw: RawCentroid) -> Result<Centroid, DiarError> {
    let vector: Vector = raw.embedding.as_slice().try_into().map_err(|_| {
        DiarError::Post(format!(
            "centroid of {} has {} dimensions, expected {EMBEDDING_DIM}",
            raw.label,
            raw.embedding.len()
        ))
    })?;
    Ok(Centroid {
        label: SpeakerLabel::new(raw.label),
        vector,
        chunk_count: u32::try_from(raw.chunk_count).unwrap_or(u32::MAX),
        speech_seconds: raw.speech_seconds,
    })
}

/// Maps a backend result: turns keep the backend's labels, centroids stay keyed by label, and
/// nothing is computed or kept for centroids unless the request asked for them.
///
/// # Errors
///
/// [`DiarError::Post`] when a centroid is not 256-dimensional.
#[cfg(any(test, feature = "test-support", feature = "backend"))]
pub(crate) fn map_result(
    raw: RawDiarization,
    opts: DiarOptions,
    timings: DiarTimings,
) -> Result<Diarization, DiarError> {
    let exclusive = turns(raw.exclusive_segments);
    let mut speakers: Vec<&SpeakerLabel> = exclusive.iter().map(|t| &t.speaker).collect();
    speakers.sort();
    speakers.dedup();
    let num_speakers = u32::try_from(speakers.len()).unwrap_or(u32::MAX);
    let centroids = if opts.return_centroids {
        raw.centroids
            .into_iter()
            .map(centroid)
            .collect::<Result<_, _>>()?
    } else {
        Vec::new()
    };
    Ok(Diarization {
        exclusive,
        overlapping: turns(raw.segments),
        centroids,
        num_speakers,
        rttm: raw.rttm,
        gender: None,
        timings,
    })
}

/// Regions where at least two turns are active at once and that last at least `min_duration`.
///
/// A port of `_overlap_regions` in `v0.6.1:backend/app/transcription/diarizer_native.py`: a sweep
/// over turn starts and ends, where at equal times an end sorts before a start, so turns that
/// touch end to end are not an overlap.
#[must_use]
pub(crate) fn overlap_regions(overlapping: &[Turn], min_duration: f64) -> OverlapInfo {
    let mut events: Vec<(f64, i32)> = overlapping
        .iter()
        .flat_map(|t| [(t.start, 1), (t.end, -1)])
        .collect();
    events.sort_by(|a, b| a.0.total_cmp(&b.0).then(a.1.cmp(&b.1)));
    let mut regions = Vec::new();
    let mut depth = 0;
    let mut open: Option<f64> = None;
    for (t, delta) in events {
        depth += delta;
        match (depth >= 2, open) {
            (true, None) => open = Some(t),
            (false, Some(start)) => {
                if t - start >= min_duration {
                    regions.push(Region { start, end: t });
                }
                open = None;
            }
            _ => {}
        }
    }
    OverlapInfo { regions }
}

/// The centroid rows of the old `/diarize` reply: row `i` is the centroid of `SPEAKER_{i:02d}`,
/// and a speaker without a centroid gets a **row of zeros**. The old Python client skips a
/// zero-norm row, so no row is ever mislabelled.
///
/// The row count is one past the highest speaker index seen in the turns or the centroids.
#[cfg(test)]
#[must_use]
pub(crate) fn dense_centroid_rows(d: &Diarization) -> Vec<Vec<f32>> {
    let from_turns = d
        .exclusive
        .iter()
        .chain(&d.overlapping)
        .filter_map(|t| t.speaker.index());
    let from_centroids = d.centroids.iter().filter_map(|c| c.label.index());
    let rows = from_turns.chain(from_centroids).max().map_or(0, |m| m + 1);
    let mut out = vec![vec![0.0_f32; EMBEDDING_DIM]; rows];
    for c in &d.centroids {
        if let Some(row) = c.label.index().and_then(|i| out.get_mut(i)) {
            row.copy_from_slice(&c.vector);
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn turn(s: f64, e: f64, who: usize) -> Turn {
        Turn {
            start: s,
            end: e,
            speaker: SpeakerLabel::from_index(who),
        }
    }

    fn raw_turn(s: f64, e: f64, who: usize) -> RawTurn {
        RawTurn {
            start: s,
            end: e,
            speaker: SpeakerLabel::from_index(who).to_string(),
        }
    }

    fn raw_centroid(who: usize, first: f32) -> RawCentroid {
        let mut embedding = vec![0.0; EMBEDDING_DIM];
        embedding[0] = first;
        RawCentroid {
            label: SpeakerLabel::from_index(who).to_string(),
            embedding,
            chunk_count: 4,
            speech_seconds: 12.5,
        }
    }

    #[test]
    fn overlap_needs_two_active_and_the_minimum_duration() {
        let t = [turn(0.0, 10.0, 0), turn(4.0, 4.2, 1), turn(6.0, 7.0, 1)];
        let info = overlap_regions(&t, 0.25);
        assert_eq!(
            info.regions,
            vec![Region {
                start: 6.0,
                end: 7.0
            }]
        );
        assert!((info.duration() - 1.0).abs() < 1e-9);
        assert_eq!(overlap_regions(&t, 0.1).regions.len(), 2);
    }

    #[test]
    fn turns_that_only_touch_are_not_an_overlap() {
        let t = [turn(0.0, 5.0, 0), turn(5.0, 9.0, 1)];
        assert!(overlap_regions(&t, 0.0).regions.is_empty());
    }

    #[test]
    fn three_speakers_make_one_region_until_depth_drops_below_two() {
        let t = [turn(0.0, 6.0, 0), turn(1.0, 5.0, 1), turn(2.0, 3.0, 2)];
        assert_eq!(
            overlap_regions(&t, 0.0).regions,
            vec![Region {
                start: 1.0,
                end: 5.0
            }]
        );
    }

    #[test]
    fn labels_and_order_are_kept() {
        let raw = RawDiarization {
            segments: vec![raw_turn(0.0, 3.0, 1), raw_turn(2.0, 5.0, 0)],
            exclusive_segments: vec![raw_turn(0.0, 2.0, 1), raw_turn(2.0, 5.0, 0)],
            centroids: vec![],
            rttm: "SPEAKER ...".into(),
        };
        let d = map_result(raw, DiarOptions::default(), DiarTimings::default()).expect("mapped");
        assert_eq!(d.exclusive[0].speaker.as_str(), "SPEAKER_01");
        assert_eq!(d.overlapping[1].speaker.as_str(), "SPEAKER_00");
        assert_eq!(d.num_speakers, 2);
        assert_eq!(d.rttm, "SPEAKER ...");
    }

    #[test]
    fn return_centroids_false_yields_none() {
        let raw = RawDiarization {
            exclusive_segments: vec![raw_turn(0.0, 2.0, 0)],
            centroids: vec![raw_centroid(0, 1.0)],
            ..RawDiarization::default()
        };
        let d = map_result(raw, DiarOptions::default(), DiarTimings::default()).expect("mapped");
        assert!(d.centroids.is_empty());
    }

    #[test]
    fn centroids_are_label_keyed() {
        // SPEAKER_01 has no centroid (speakrs omits it); SPEAKER_02 must not take its slot.
        let raw = RawDiarization {
            exclusive_segments: vec![
                raw_turn(0.0, 1.0, 0),
                raw_turn(1.0, 2.0, 1),
                raw_turn(2.0, 3.0, 2),
            ],
            centroids: vec![raw_centroid(0, 1.0), raw_centroid(2, 1.0)],
            ..RawDiarization::default()
        };
        let opts = DiarOptions {
            return_centroids: true,
            request_gender: false,
        };
        let d = map_result(raw, opts, DiarTimings::default()).expect("mapped");
        let labels: Vec<&str> = d.centroids.iter().map(|c| c.label.as_str()).collect();
        assert_eq!(labels, ["SPEAKER_00", "SPEAKER_02"]);
    }

    #[test]
    fn centroid_holes_are_padded_with_zero_rows() {
        let raw = RawDiarization {
            exclusive_segments: vec![
                raw_turn(0.0, 1.0, 0),
                raw_turn(1.0, 2.0, 1),
                raw_turn(2.0, 3.0, 2),
            ],
            centroids: vec![raw_centroid(0, 1.0), raw_centroid(2, 1.0)],
            ..RawDiarization::default()
        };
        let opts = DiarOptions {
            return_centroids: true,
            request_gender: false,
        };
        let d = map_result(raw, opts, DiarTimings::default()).expect("mapped");
        let rows = dense_centroid_rows(&d);
        assert_eq!(rows.len(), 3);
        assert!((rows[0][0] - 1.0).abs() < 1e-9);
        assert!(rows[1].iter().all(|x| *x == 0.0), "the hole is a zero row");
        assert!((rows[2][0] - 1.0).abs() < 1e-9, "SPEAKER_02 stays in row 2");
    }

    #[test]
    fn a_wrong_sized_centroid_is_refused() {
        let mut bad = raw_centroid(0, 1.0);
        bad.embedding.truncate(10);
        let raw = RawDiarization {
            centroids: vec![bad],
            ..RawDiarization::default()
        };
        let opts = DiarOptions {
            return_centroids: true,
            request_gender: false,
        };
        assert!(map_result(raw, opts, DiarTimings::default()).is_err());
    }
}
