//! The transcript types the assembly works on.
//!
//! They carry exactly what the engine's `AssignedSegment` carries, plus the transient overlap
//! margin the boundary smoother reads. The server converts to and from the proto messages; this
//! crate depends on no other engine crate.

/// One recognised word with its speaker once assigned. Times are seconds on the file timeline.
#[derive(Debug, Clone, PartialEq)]
pub struct Word {
    /// The word as the recogniser spelled it, with its leading space.
    pub text: String,
    /// Start, in seconds.
    pub start: f64,
    /// End, in seconds.
    pub end: f64,
    /// Whisper word probability, or the Parakeet token-confidence aggregate.
    pub probability: f64,
    /// Speaker label; `None` until [`crate::assign_speakers`] has run.
    pub speaker: Option<String>,
    /// Top-1 minus top-2 speaker overlap in seconds (f32 precision), written by the assignment
    /// and read by the smoother's second phase; never leaves the engine.
    pub overlap_margin: Option<f64>,
}

impl Word {
    /// A word with no speaker yet.
    #[must_use]
    pub fn new(text: impl Into<String>, start: f64, end: f64, probability: f64) -> Self {
        Self {
            text: text.into(),
            start,
            end,
            probability,
            speaker: None,
            overlap_margin: None,
        }
    }
}

/// One transcript segment.
#[derive(Debug, Clone, PartialEq)]
pub struct Segment {
    /// The segment's text.
    pub text: String,
    /// Start, in seconds.
    pub start: f64,
    /// End, in seconds.
    pub end: f64,
    /// Speaker label; `None` until assigned.
    pub speaker: Option<String>,
    /// Its words; empty for a transcript that is timed by segment only.
    pub words: Vec<Word>,
}

impl Segment {
    /// A segment with no speaker yet.
    #[must_use]
    pub fn new(text: impl Into<String>, start: f64, end: f64, words: Vec<Word>) -> Self {
        Self {
            text: text.into(),
            start,
            end,
            speaker: None,
            words,
        }
    }
}

/// One diarization turn: who spoke between `start` and `end`.
#[derive(Debug, Clone, PartialEq)]
pub struct Turn {
    /// Start, in seconds.
    pub start: f64,
    /// End, in seconds.
    pub end: f64,
    /// Speaker label, for example `SPEAKER_00`.
    pub speaker: String,
}

/// How turns reach the text.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Granularity {
    /// Each timed word takes the speaker it overlaps most.
    Word,
    /// Each segment takes the speaker it overlaps most and its words inherit it (a transcription
    /// model whose word times are absent or not trusted).
    Segment,
}
