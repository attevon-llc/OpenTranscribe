//! The alignment pass of a job: Whisper's words re-timed over the whole recording.

use ot_engine_align::{AlignError, AlignReport, AlignSegment, AlignWord, Aligner};
use ot_engine_core::EngineError;
use ot_engine_proto::v1 as pb;

/// Re-times the words of `segments` with `aligner` over the whole recording `pcm`.
///
/// # Errors
///
/// `UNAVAILABLE` when the device fails, `INTERNAL` when a re-timed word breaks the word
/// contract; a chunk that cannot be aligned keeps its times.
pub(crate) fn align_segments(
    aligner: &Aligner,
    pcm: &[f32],
    segments: &mut [pb::Segment],
) -> Result<AlignReport, EngineError> {
    let mut work: Vec<AlignSegment> = segments
        .iter()
        .map(|s| AlignSegment {
            start_s: s.start_s,
            end_s: s.end_s,
            words: s
                .words
                .iter()
                .map(|w| AlignWord {
                    text: w.word.clone(),
                    start_s: w.start_s,
                    end_s: w.end_s,
                })
                .collect(),
        })
        .collect();
    let report = aligner.align(pcm, &mut work).map_err(|e| match e {
        AlignError::Device(m) => EngineError::Unavailable(format!("alignment: {m}")),
        AlignError::Model(m) => EngineError::Internal(format!("alignment: {m}")),
    })?;
    for (si, (seg, done)) in segments.iter_mut().zip(work).enumerate() {
        let mut prev_start = f64::NEG_INFINITY;
        for (w, a) in seg.words.iter_mut().zip(done.words) {
            // The word contract `ot_engine_asr::validate_words` holds the recogniser to; the
            // aligner keeps it by construction, so a violation is a bug, not a bad chunk.
            if !(a.start_s < a.end_s && a.start_s >= prev_start) {
                return Err(EngineError::Internal(format!(
                    "alignment broke the word order of segment {si}: {a:?}"
                )));
            }
            prev_start = a.start_s;
            w.start_s = a.start_s;
            w.end_s = a.end_s;
        }
    }
    Ok(report)
}
