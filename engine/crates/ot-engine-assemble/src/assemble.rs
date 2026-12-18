//! The whole post-processing chain, in the order the Python finalize stage runs it.

use crate::assign::assign_speakers;
use crate::clamp::clamp_overlapping_timestamps;
use crate::dedup::deduplicate_segments;
use crate::error::AssembleError;
use crate::punkt::PunktTokenizer;
use crate::resegment::finalize_segments;
use crate::sentences::split_sentences;
use crate::smooth::SmoothingConfig;
use crate::types::{Granularity, Segment, Turn};

/// The speaker given to everything when there is no diarization.
pub(crate) const SOLO_SPEAKER: &str = "SPEAKER_00";

/// Settings of [`assemble`].
#[derive(Debug, Clone, PartialEq)]
pub struct AssembleConfig {
    /// Split sentences, remove duplicates and clamp overlaps before assigning speakers
    /// (`enable_dedup`). Without turns this always happens.
    pub dedup: bool,
    /// How turns reach the text.
    pub granularity: Granularity,
    /// Boundary smoothing; `None` leaves it off.
    pub smoothing: Option<SmoothingConfig>,
}

impl Default for AssembleConfig {
    fn default() -> Self {
        Self {
            dedup: true,
            granularity: Granularity::Word,
            smoothing: Some(SmoothingConfig::default()),
        }
    }
}

/// A finished transcript: segments with a speaker on each segment and word.
#[derive(Debug, Clone, PartialEq)]
pub struct Assigned {
    /// The segments, in time order.
    pub segments: Vec<Segment>,
}

/// Sentence splitting, dedup and overlap clamping (`clean_segments`). With no `splitter`
/// sentences are left whole, which is what the Python does when the NLTK model is missing.
#[must_use]
pub fn clean_segments(segments: Vec<Segment>, splitter: Option<&PunktTokenizer>) -> Vec<Segment> {
    let split = match splitter {
        Some(tokenizer) => split_sentences(segments, tokenizer),
        None => segments,
    };
    let mut deduplicated = deduplicate_segments(split);
    clamp_overlapping_timestamps(&mut deduplicated);
    deduplicated
}

/// Turns raw recognition and diarization into the transcript the application stores: clean,
/// assign speakers (everything is `SPEAKER_00` without turns), smooth speaker boundaries, split
/// at speaker changes and merge.
///
/// This is [`assign_transcript`] then [`finish_transcript`]; a caller that changes word speakers
/// in between (the acoustic re-check, [`crate::Recheck`]) calls them itself.
///
/// # Errors
///
/// A time in the input is not finite.
pub fn assemble(
    raw: &[Segment],
    turns: &[Turn],
    config: &AssembleConfig,
    splitter: Option<&PunktTokenizer>,
) -> Result<Assigned, AssembleError> {
    let segments = assign_transcript(raw, turns, config, splitter)?;
    Ok(finish_transcript(segments, config))
}

/// The first half of [`assemble`]: cleaned segments with a speaker on each segment and word,
/// before boundary smoothing.
///
/// # Errors
///
/// A time in the input is not finite.
pub fn assign_transcript(
    raw: &[Segment],
    turns: &[Turn],
    config: &AssembleConfig,
    splitter: Option<&PunktTokenizer>,
) -> Result<Vec<Segment>, AssembleError> {
    check_finite(raw, turns)?;
    let mut segments = raw.to_vec();
    if turns.is_empty() {
        segments = clean_segments(segments, splitter);
        for segment in &mut segments {
            segment.speaker = Some(SOLO_SPEAKER.to_owned());
            for word in &mut segment.words {
                word.speaker = Some(SOLO_SPEAKER.to_owned());
            }
        }
    } else {
        if config.dedup {
            segments = clean_segments(segments, splitter);
        }
        assign_speakers(&mut segments, turns, config.granularity);
    }
    Ok(segments)
}

/// The second half of [`assemble`]: boundary smoothing, resegmentation at speaker changes and
/// merging.
#[must_use]
pub fn finish_transcript(segments: Vec<Segment>, config: &AssembleConfig) -> Assigned {
    Assigned {
        segments: finalize_segments(segments, config.smoothing.as_ref()),
    }
}

fn check_finite(raw: &[Segment], turns: &[Turn]) -> Result<(), AssembleError> {
    let bad = |what: &'static str, index: usize| AssembleError::NotFinite { what, index };
    for (i, segment) in raw.iter().enumerate() {
        if !(segment.start.is_finite() && segment.end.is_finite()) {
            return Err(bad("segment", i));
        }
        if segment
            .words
            .iter()
            .any(|w| !(w.start.is_finite() && w.end.is_finite()))
        {
            return Err(bad("word", i));
        }
    }
    match turns
        .iter()
        .position(|t| !(t.start.is_finite() && t.end.is_finite()))
    {
        Some(i) => Err(bad("turn", i)),
        None => Ok(()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::types::Word;

    fn segment(text: &str, start: f64, end: f64) -> Segment {
        let word = Word::new(format!(" {text}"), start, end, 1.0);
        Segment::new(text, start, end, vec![word])
    }

    fn turn(start: f64, end: f64, speaker: &str) -> Turn {
        Turn {
            start,
            end,
            speaker: speaker.to_owned(),
        }
    }

    #[test]
    fn without_turns_everything_is_the_solo_speaker() {
        let raw = [segment("one", 0.0, 1.0), segment("two", 1.0, 2.0)];
        let out = assemble(&raw, &[], &AssembleConfig::default(), None).unwrap();
        assert_eq!(out.segments.len(), 1, "same speaker, merged");
        assert!(
            out.segments[0]
                .words
                .iter()
                .all(|w| w.speaker.as_deref() == Some(SOLO_SPEAKER))
        );
        assert_eq!(out.segments[0].text, "one two");
    }

    #[test]
    fn turns_split_the_transcript_by_speaker() {
        let raw = [segment("one", 0.0, 1.0), segment("two", 3.0, 4.0)];
        let turns = [turn(0.0, 2.0, "A"), turn(2.0, 5.0, "B")];
        let out = assemble(&raw, &turns, &AssembleConfig::default(), None).unwrap();
        let speakers: Vec<_> = out.segments.iter().map(|s| s.speaker.as_deref()).collect();
        assert_eq!(speakers, [Some("A"), Some("B")]);
    }

    #[test]
    fn a_time_that_is_not_finite_is_refused() {
        let mut bad = segment("one", 0.0, 1.0);
        bad.words[0].end = f64::NAN;
        assert_eq!(
            assemble(&[bad], &[], &AssembleConfig::default(), None),
            Err(AssembleError::NotFinite {
                what: "word",
                index: 0
            })
        );
        let turns = [turn(0.0, f64::INFINITY, "A")];
        assert_eq!(
            assemble(&[], &turns, &AssembleConfig::default(), None),
            Err(AssembleError::NotFinite {
                what: "turn",
                index: 0
            })
        );
    }
}
