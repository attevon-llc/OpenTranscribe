//! `ASSIGNED` assembly: the recogniser's segments and the diarizer's turns as the transcript the
//! application stores, put together by `ot-engine-assemble` (the port of the Python finalize
//! stage, equal to it on the committed goldens).
//!
//! [`AssemblyPlan`] is what the request asks for; [`assign`] runs it. Everything that is
//! compute, not routing, lives here so the golden test (`tests/assigned_goldens.rs`) drives the
//! same function the job pipeline does.

use ot_engine_assemble::{
    AssembleConfig, Granularity, PunktTokenizer, Segment, SmoothingConfig, Turn, Word, assemble,
    drop_fillers,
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
}

impl Default for AssemblyPlan {
    fn default() -> Self {
        Self {
            assigned: false,
            deduplicate: true,
            smoothing: SmoothingConfig::default(),
            drop_fillers: false,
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
        })
    }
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
pub fn to_assembly(segments: &[pb::Segment]) -> Vec<Segment> {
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
pub fn without_fillers(segments: &[pb::Segment]) -> Vec<pb::Segment> {
    to_wire(drop_fillers(to_assembly(segments)))
}

/// The transcript with speakers assigned: cleaned (sentences, duplicates, overlaps), each word
/// given the speaker it overlaps most, boundary-smoothed, split at speaker changes and merged.
/// With no turns every segment and word is `SPEAKER_00`.
///
/// `punkt` splits sentences; without it sentences are left whole.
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
    let done = assemble(&raw, &turns, &config, punkt)
        .map_err(|e| EngineError::Internal(format!("assembling the transcript: {e}")))?;
    Ok(assigned_wire(done.segments))
}
