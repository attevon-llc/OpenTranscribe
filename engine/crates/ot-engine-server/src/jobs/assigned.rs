//! `ASSIGNED` assembly: the recogniser's segments and the diarizer's turns as the transcript the
//! application stores, put together by `ot-engine-assemble` (the port of the Python finalize
//! stage, equal to it on the committed goldens).
//!
//! [`AssemblyPlan`] is what the request asks for; [`assign`] runs it. Everything that is
//! compute, not routing, lives here so the golden test (`tests/assigned_goldens.rs`) drives the
//! same function the job pipeline does.

use ot_engine_assemble::{
    AssembleConfig, Candidate, Granularity, PunktTokenizer, Recheck, RecheckConfig, Segment,
    SmoothingConfig, Turn, Word, assign_transcript, drop_fillers, finish_transcript,
};
use ot_engine_core::EngineError;
use ot_engine_proto::v1 as pb;

use crate::ingest;

/// How a job's result is put together (`SubmitRequest.assembly`).
#[derive(Debug, Clone, PartialEq)]
pub struct AssemblyPlan {
    /// The engine assigns speakers and returns `assigned_segments`.
    pub assigned: bool,
    /// Split sentences, drop duplicates and clamp overlaps before speakers are assigned.
    pub deduplicate: bool,
    /// Boundary smoothing.
    pub smoothing: SmoothingConfig,
    /// Drop hesitation sounds from a Parakeet transcript.
    pub drop_fillers: bool,
    /// The acoustic re-check of short words' speakers; `None` leaves it off.
    pub recheck: Option<RecheckConfig>,
}

impl Default for AssemblyPlan {
    fn default() -> Self {
        Self {
            assigned: false,
            deduplicate: true,
            smoothing: SmoothingConfig::default(),
            drop_fillers: false,
            recheck: None,
        }
    }
}

impl AssemblyPlan {
    /// The plan a request asks for; an absent `assembly` is `RAW` with the defaults.
    ///
    /// # Errors
    ///
    /// A smoothing value that is not a finite, non-negative number.
    pub fn from_request(options: Option<&pb::AssemblyOptions>) -> Result<Self, EngineError> {
        let Some(options) = options else {
            return Ok(Self::default());
        };
        let smoothing = match &options.smoothing {
            Some(s) => smoothing_of(s)?,
            None => SmoothingConfig::default(),
        };
        Ok(Self {
            assigned: options.mode() == pb::AssemblyMode::Assigned,
            deduplicate: options.deduplicate.unwrap_or(true),
            smoothing,
            drop_fillers: options.drop_fillers,
            recheck: options
                .boundary
                .as_ref()
                .map(recheck_of)
                .transpose()?
                .flatten(),
        })
    }
}

/// The longest word the re-check may consider: its padded window must stay inside the speaker
/// model's 10 s window, or the span is tiled into several embeddings.
const MAX_RECHECK_WORD_DUR_S: f64 = 8.0;

/// The re-check a request asks for. A zero margin or duration is the backend saying "not set":
/// the engine's default applies.
fn recheck_of(b: &pb::BoundaryOptions) -> Result<Option<RecheckConfig>, EngineError> {
    if !b.acoustic_recheck_enabled {
        return Ok(None);
    }
    for (name, value) in [
        ("acoustic_cosine_margin", b.acoustic_cosine_margin),
        ("acoustic_max_word_dur_s", b.acoustic_max_word_dur_s),
    ] {
        if !value.is_finite() || value < 0.0 {
            return Err(ingest::invalid(&format!(
                "assembly.boundary.{name} must be a finite, non-negative number"
            )));
        }
    }
    let or_default = |value: f64, default: f64| if value > 0.0 { value } else { default };
    Ok(Some(RecheckConfig {
        cosine_margin: or_default(
            b.acoustic_cosine_margin,
            RecheckConfig::default().cosine_margin,
        ),
        max_word_dur: or_default(
            b.acoustic_max_word_dur_s,
            RecheckConfig::default().max_word_dur,
        )
        .min(MAX_RECHECK_WORD_DUR_S),
    }))
}

fn smoothing_of(s: &pb::SmoothingOptions) -> Result<SmoothingConfig, EngineError> {
    for (name, value) in [
        ("max_island_duration_s", s.max_island_duration_s),
        ("min_silent_gap_s", s.min_silent_gap_s),
        ("margin_threshold", s.margin_threshold),
    ] {
        if !value.is_finite() || value < 0.0 {
            return Err(ingest::invalid(&format!(
                "assembly.smoothing.{name} must be a finite, non-negative number"
            )));
        }
    }
    Ok(SmoothingConfig {
        enabled: s.enabled,
        max_island_words: count(s.max_island_words),
        max_island_duration: s.max_island_duration_s,
        min_flank_words: count(s.min_flank_words),
        min_silent_gap: s.min_silent_gap_s,
        margin_threshold: s.margin_threshold,
    })
}

fn count(n: u32) -> usize {
    usize::try_from(n).unwrap_or(usize::MAX)
}

/// The recogniser's segments as the assembly's types.
#[must_use]
pub(crate) fn to_assembly(segments: &[pb::Segment]) -> Vec<Segment> {
    segments
        .iter()
        .map(|s| {
            Segment::new(
                s.text.clone(),
                s.start_s,
                s.end_s,
                s.words
                    .iter()
                    .map(|w| Word::new(w.word.clone(), w.start_s, w.end_s, w.probability))
                    .collect(),
            )
        })
        .collect()
}

fn to_wire(segments: Vec<Segment>) -> Vec<pb::Segment> {
    segments
        .into_iter()
        .map(|s| pb::Segment {
            text: s.text,
            start_s: s.start,
            end_s: s.end,
            words: s
                .words
                .into_iter()
                .map(|w| pb::Word {
                    word: w.text,
                    start_s: w.start,
                    end_s: w.end,
                    probability: w.probability,
                })
                .collect(),
        })
        .collect()
}

fn assigned_wire(segments: Vec<Segment>) -> Vec<pb::AssignedSegment> {
    segments
        .into_iter()
        .map(|s| pb::AssignedSegment {
            text: s.text,
            start_s: s.start,
            end_s: s.end,
            speaker: s.speaker.unwrap_or_default(),
            words: s
                .words
                .into_iter()
                .map(|w| pb::AssignedWord {
                    word: w.text,
                    start_s: w.start,
                    end_s: w.end,
                    probability: w.probability,
                    speaker: w.speaker.unwrap_or_default(),
                })
                .collect(),
        })
        .collect()
}

/// The segments without their hesitation sounds, for a `RAW` result.
#[must_use]
pub(crate) fn without_fillers(segments: &[pb::Segment]) -> Vec<pb::Segment> {
    to_wire(drop_fillers(to_assembly(segments)))
}

/// A transcript with speakers assigned, before boundary smoothing: where the acoustic re-check
/// may still move words.
#[derive(Debug)]
pub(crate) struct Prepared {
    segments: Vec<Segment>,
    config: AssembleConfig,
    /// The words the re-check wants embedded; empty without a re-check.
    pub candidates: Vec<Candidate>,
}

/// The first half of [`assign`]: the transcript cleaned (sentences, duplicates, overlaps) and each
/// word given the speaker it overlaps most. With no turns every segment and word is `SPEAKER_00`.
/// `recheck` names the words it wants embedded in [`Prepared::candidates`].
///
/// `punkt` splits sentences; without it sentences are left whole.
///
/// # Errors
///
/// A time in the transcript or the turns is not finite.
pub(crate) fn prepare(
    plan: &AssemblyPlan,
    segments: &[pb::Segment],
    records: &[pb::DiarizeRecord],
    punkt: Option<&PunktTokenizer>,
    recheck: Option<&Recheck>,
) -> Result<Prepared, EngineError> {
    let mut raw = to_assembly(segments);
    if plan.drop_fillers {
        raw = drop_fillers(raw);
    }
    let turns: Vec<Turn> = records
        .iter()
        .map(|r| Turn {
            start: r.start_s,
            end: r.end_s,
            speaker: r.speaker.clone(),
        })
        .collect();
    let config = AssembleConfig {
        dedup: plan.deduplicate,
        granularity: Granularity::Word,
        smoothing: Some(plan.smoothing.clone()),
    };
    let segments = assign_transcript(&raw, &turns, &config, punkt)
        .map_err(|e| EngineError::Internal(format!("assembling the transcript: {e}")))?;
    let candidates = recheck.map_or_else(Vec::new, |r| r.candidates(&segments));
    Ok(Prepared {
        segments,
        config,
        candidates,
    })
}

/// The second half of [`assign`]: moves the candidate words whose embeddings (`vectors`, one per
/// [`Prepared::candidates`] entry) match another speaker, then smooths boundaries, splits at
/// speaker changes and merges. Returns the transcript and how many words moved.
#[must_use]
pub(crate) fn finish(
    mut prepared: Prepared,
    recheck: Option<(&Recheck, &[Option<Vec<f32>>])>,
) -> (Vec<pb::AssignedSegment>, usize) {
    let moved = recheck.map_or(0, |(r, vectors)| {
        r.apply(&mut prepared.segments, &prepared.candidates, vectors)
    });
    let done = finish_transcript(prepared.segments, &prepared.config);
    (assigned_wire(done.segments), moved)
}

/// The transcript with speakers assigned: cleaned (sentences, duplicates, overlaps), each word
/// given the speaker it overlaps most, boundary-smoothed, split at speaker changes and merged.
/// With no turns every segment and word is `SPEAKER_00`. This is `prepare` then `finish`
/// without the acoustic re-check, which needs the speaker model between the two.
///
/// # Errors
///
/// A time in the transcript or the turns is not finite.
pub fn assign(
    plan: &AssemblyPlan,
    segments: &[pb::Segment],
    records: &[pb::DiarizeRecord],
    punkt: Option<&PunktTokenizer>,
) -> Result<Vec<pb::AssignedSegment>, EngineError> {
    Ok(finish(prepare(plan, segments, records, punkt, None)?, None).0)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn boundary(enabled: bool, margin: f64, dur: f64) -> pb::BoundaryOptions {
        pb::BoundaryOptions {
            acoustic_recheck_enabled: enabled,
            acoustic_cosine_margin: margin,
            acoustic_max_word_dur_s: dur,
        }
    }

    fn plan_of(b: pb::BoundaryOptions) -> Result<AssemblyPlan, EngineError> {
        AssemblyPlan::from_request(Some(&pb::AssemblyOptions {
            mode: pb::AssemblyMode::Assigned.into(),
            boundary: Some(b),
            ..Default::default()
        }))
    }

    #[test]
    fn the_recheck_is_off_unless_the_request_enables_it() {
        assert_eq!(
            plan_of(boundary(false, 0.2, 0.5)).expect("plan").recheck,
            None
        );
        assert_eq!(
            AssemblyPlan::from_request(None).expect("plan").recheck,
            None
        );
    }

    #[test]
    fn the_recheck_takes_the_requested_values_and_defaults_for_zero() {
        let set = plan_of(boundary(true, 0.2, 0.5)).expect("plan").recheck;
        assert_eq!(
            set,
            Some(RecheckConfig {
                cosine_margin: 0.2,
                max_word_dur: 0.5
            })
        );
        let unset = plan_of(boundary(true, 0.0, 0.0)).expect("plan").recheck;
        assert_eq!(unset, Some(RecheckConfig::default()));
        let long = plan_of(boundary(true, 0.0, 60.0)).expect("plan").recheck;
        assert_eq!(long.map(|c| c.max_word_dur), Some(MAX_RECHECK_WORD_DUR_S));
    }

    #[test]
    fn a_bad_recheck_value_is_refused() {
        assert!(plan_of(boundary(true, -0.1, 1.0)).is_err());
        assert!(plan_of(boundary(true, 0.1, f64::NAN)).is_err());
    }

    fn word(text: &str, start: f64, end: f64) -> pb::Word {
        pb::Word {
            word: text.to_owned(),
            start_s: start,
            end_s: end,
            probability: 1.0,
        }
    }

    fn turn(start: f64, end: f64, speaker: &str) -> pb::DiarizeRecord {
        pb::DiarizeRecord {
            start_s: start,
            end_s: end,
            speaker: speaker.to_owned(),
        }
    }

    /// A long turn of A with a short "yeah" inside it that is B by voice.
    #[test]
    fn the_recheck_moves_an_absorbed_word_and_the_transcript_splits_there() {
        let segments = [pb::Segment {
            text: "so we went there yeah and then left".into(),
            start_s: 0.0,
            end_s: 8.0,
            words: vec![
                word(" so", 0.0, 0.5),
                word(" we", 0.5, 1.0),
                word(" went", 1.0, 1.5),
                word(" there", 1.5, 2.0),
                word(" yeah", 5.0, 5.3),
                word(" and", 6.0, 6.5),
                word(" then", 6.5, 7.0),
                word(" left", 7.0, 7.5),
            ],
        }];
        let records = [turn(0.0, 8.0, "A"), turn(20.0, 30.0, "B")];
        let mut plan = AssemblyPlan {
            assigned: true,
            ..AssemblyPlan::default()
        };
        plan.smoothing.enabled = false;
        let recheck = Recheck::new(
            &[
                ot_engine_assemble::Centroid {
                    label: "A".into(),
                    vector: vec![1.0, 0.0],
                },
                ot_engine_assemble::Centroid {
                    label: "B".into(),
                    vector: vec![0.0, 1.0],
                },
            ],
            &[ot_engine_assemble::Span {
                start: 5.0,
                end: 5.4,
            }],
            RecheckConfig::default(),
        )
        .expect("two speakers");
        let prepared = prepare(&plan, &segments, &records, None, Some(&recheck)).expect("prepared");
        assert_eq!(
            prepared.candidates.len(),
            1,
            "only the short word in the overlap"
        );
        let vectors = vec![Some(vec![0.0_f32, 1.0])];
        let (assigned, moved) = finish(prepared, Some((&recheck, &vectors)));
        assert_eq!(moved, 1);
        let speakers: Vec<_> = assigned.iter().map(|s| s.speaker.as_str()).collect();
        assert_eq!(speakers, ["A", "B", "A"]);
        assert_eq!(assigned[1].text.trim(), "yeah");
    }

    #[test]
    fn without_a_recheck_the_word_stays_with_the_dominant_speaker() {
        let segments = [pb::Segment {
            text: "so yeah".into(),
            start_s: 0.0,
            end_s: 6.0,
            words: vec![word(" so", 0.0, 0.5), word(" yeah", 5.0, 5.3)],
        }];
        let plan = AssemblyPlan {
            assigned: true,
            ..AssemblyPlan::default()
        };
        let got = assign(&plan, &segments, &[turn(0.0, 8.0, "A")], None).expect("assigned");
        assert_eq!(got.len(), 1);
        assert_eq!(got[0].speaker, "A");
    }
}
