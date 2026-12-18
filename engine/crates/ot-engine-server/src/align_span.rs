//! `MediaService.Align`: the words of one edited segment, forced-aligned against the audio of its
//! span.
//!
//! The segment is a stretch of the recording (a few seconds), so the audio is decoded for that
//! stretch alone (`ot_engine_audio::ffmpeg::media::decode_span`) and the same CTC aligner a job
//! uses (`crate::align`) re-times the text's whitespace tokens over it. The aligner is built to
//! keep a recogniser's times when a chunk cannot be aligned; here there are no recogniser times,
//! so a chunk it could not align is an error, never a reply with made-up times.

use ot_engine_align::{AlignError, AlignReport, AlignSegment, AlignWord, Aligner};
use ot_engine_core::EngineError;
use ot_engine_proto::v1 as pb;

use crate::ingest::invalid;

/// Longest span accepted, seconds: a segment is seconds; this bounds the samples held.
pub(crate) const MAX_SPAN_S: f64 = 300.0;
/// Longest text accepted, bytes.
pub(crate) const MAX_TEXT_BYTES: usize = 64 * 1024;
/// The decoded PCM's sampling rate, Hz.
const SAMPLE_RATE: f64 = 16_000.0;

/// What the handler needs of an aligner, so its logic is tested without a model.
pub(crate) trait SegmentAligner {
    /// Re-times the words of `segments` over `pcm`, as [`Aligner::align`].
    ///
    /// # Errors
    ///
    /// [`AlignError`] when the model or its device fails.
    fn align(&self, pcm: &[f32], segments: &mut [AlignSegment]) -> Result<AlignReport, AlignError>;
}

impl SegmentAligner for Aligner {
    fn align(&self, pcm: &[f32], segments: &mut [AlignSegment]) -> Result<AlignReport, AlignError> {
        Aligner::align(self, pcm, segments)
    }
}

/// A request that passed the checks that need no audio.
#[derive(Debug, PartialEq)]
pub(crate) struct Span {
    /// Start, seconds on the recording.
    pub start_s: f64,
    /// End, seconds on the recording.
    pub end_s: f64,
    /// The text's whitespace tokens, in order.
    pub tokens: Vec<String>,
}

/// Checks the span and the text.
///
/// # Errors
///
/// `InvalidArgument` for a missing, non-finite, negative, empty or over-long span, or a text
/// with no token or over `MAX_TEXT_BYTES`.
pub(crate) fn check(span: Option<&pb::TimeSpan>, text: &str) -> Result<Span, EngineError> {
    let span = span.ok_or_else(|| invalid("span is required"))?;
    let (start_s, end_s) = (span.start_s, span.end_s);
    if !(start_s.is_finite() && end_s.is_finite() && start_s >= 0.0 && end_s > start_s) {
        return Err(invalid(
            "span must be finite, not negative, with end after start",
        ));
    }
    if end_s - start_s > MAX_SPAN_S {
        return Err(invalid(&format!(
            "span is longer than {MAX_SPAN_S} seconds"
        )));
    }
    if text.len() > MAX_TEXT_BYTES {
        return Err(invalid("text is too long"));
    }
    let tokens: Vec<String> = text.split_whitespace().map(str::to_owned).collect();
    if tokens.is_empty() {
        return Err(invalid("text has no words"));
    }
    Ok(Span {
        start_s,
        end_s,
        tokens,
    })
}

/// Placeholder times for `tokens` over `[0, end_s]`, in proportion to their length: the aligner
/// cuts a long segment into chunks by its words' times, and these decide only where.
fn spread(tokens: &[String], end_s: f64) -> Vec<AlignWord> {
    let weights: Vec<f64> = tokens
        .iter()
        .map(|t| t.chars().count().max(1) as f64)
        .collect();
    let total: f64 = weights.iter().sum();
    let mut at = 0.0;
    tokens
        .iter()
        .zip(weights)
        .map(|(token, w)| {
            let start_s = at;
            at += end_s * w / total;
            AlignWord {
                text: token.clone(),
                start_s,
                end_s: at,
            }
        })
        .collect()
}

fn round_ms(s: f64) -> f64 {
    (s * 1000.0).round() / 1000.0
}

/// The words of `span` aligned over `pcm`, the decoded audio of the span (16 kHz mono, from the
/// span's start), with times on the recording.
///
/// # Errors
///
/// `Unavailable` when the device fails, `InvalidArgument` when `pcm` is empty or the audio
/// cannot be aligned to this text (too short, too long for the model, or too many characters),
/// `Internal` when the model or its words break the word contract.
pub(crate) fn align_span(
    aligner: &dyn SegmentAligner,
    pcm: &[f32],
    span: &Span,
) -> Result<Vec<pb::Word>, EngineError> {
    if pcm.is_empty() {
        return Err(invalid("there is no audio in the span"));
    }
    // The span can run past the end of the recording; the audio there does not exist.
    let length_s = (pcm.len() as f64 / SAMPLE_RATE).min(span.end_s - span.start_s);
    let mut segments = [AlignSegment {
        start_s: 0.0,
        end_s: length_s,
        words: spread(&span.tokens, length_s),
    }];
    let report = aligner.align(pcm, &mut segments).map_err(|e| match e {
        AlignError::Device(m) => EngineError::Unavailable(format!("alignment: {m}")),
        AlignError::Model(m) => EngineError::Internal(format!("alignment: {m}")),
    })?;
    if report.aligned == 0 || report.fallbacks > 0 {
        return Err(invalid(
            "the audio of this span cannot be aligned to this text",
        ));
    }
    let [done] = segments;
    let mut prev_start = f64::NEG_INFINITY;
    let mut words = Vec::with_capacity(done.words.len());
    for (token, w) in span.tokens.iter().zip(done.words) {
        // Rounding the offset sum to the millisecond can nudge the last word over the end.
        let start_s = round_ms(span.start_s + w.start_s).min(span.end_s);
        let end_s = round_ms(span.start_s + w.end_s).min(span.end_s);
        if !(start_s < end_s && start_s >= prev_start) {
            return Err(EngineError::Internal(format!(
                "alignment broke the word order at {token:?}: {start_s}..{end_s}"
            )));
        }
        prev_start = start_s;
        words.push(pb::Word {
            word: token.clone(),
            start_s,
            end_s,
            probability: 0.0,
        });
    }
    Ok(words)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Answers every word with a fixed 0.25 s slot from 0.1 s, and records what it was given.
    struct Slots {
        report: AlignReport,
        seen: std::sync::Mutex<Option<(usize, f64, Vec<String>)>>,
    }

    impl Slots {
        fn aligned() -> Self {
            Self {
                report: AlignReport {
                    chunks: 1,
                    aligned: 1,
                    fallbacks: 0,
                },
                seen: std::sync::Mutex::new(None),
            }
        }
    }

    impl SegmentAligner for Slots {
        fn align(
            &self,
            pcm: &[f32],
            segments: &mut [AlignSegment],
        ) -> Result<AlignReport, AlignError> {
            let seg = &mut segments[0];
            *self.seen.lock().unwrap_or_else(|e| e.into_inner()) = Some((
                pcm.len(),
                seg.end_s,
                seg.words.iter().map(|w| w.text.clone()).collect(),
            ));
            for (i, w) in seg.words.iter_mut().enumerate() {
                w.start_s = 0.1 + 0.25 * i as f64;
                w.end_s = w.start_s + 0.2;
            }
            Ok(self.report)
        }
    }

    struct Broken(AlignError);

    impl SegmentAligner for Broken {
        fn align(&self, _: &[f32], _: &mut [AlignSegment]) -> Result<AlignReport, AlignError> {
            Err(match &self.0 {
                AlignError::Device(m) => AlignError::Device(m.clone()),
                AlignError::Model(m) => AlignError::Model(m.clone()),
            })
        }
    }

    fn span(start_s: f64, end_s: f64) -> pb::TimeSpan {
        pb::TimeSpan { start_s, end_s }
    }

    #[test]
    fn the_words_come_back_on_the_recordings_timeline() {
        let text = "  a second\tedit \n";
        let checked = check(Some(&span(10.0, 12.0)), text).unwrap();
        assert_eq!(checked.tokens, ["a", "second", "edit"]);
        let aligner = Slots::aligned();
        let words = align_span(&aligner, &vec![0.0; 32_000], &checked).unwrap();
        let got: Vec<(&str, f64, f64)> = words
            .iter()
            .map(|w| (w.word.as_str(), w.start_s, w.end_s))
            .collect();
        assert_eq!(
            got,
            [
                ("a", 10.1, 10.3),
                ("second", 10.35, 10.55),
                ("edit", 10.6, 10.8)
            ]
        );
        let seen = aligner.seen.lock().unwrap().take().unwrap();
        assert_eq!(seen.0, 32_000, "the aligner got the span's samples");
        assert!(
            (seen.1 - 2.0).abs() < 1e-9,
            "its segment is the span: {seen:?}"
        );
        assert_eq!(seen.2, ["a", "second", "edit"]);
    }

    #[test]
    fn a_span_past_the_end_of_the_audio_is_aligned_over_what_exists() {
        let checked = check(Some(&span(10.0, 20.0)), "x y").unwrap();
        let aligner = Slots::aligned();
        align_span(&aligner, &vec![0.0; 16_000], &checked).unwrap();
        let seen = aligner.seen.lock().unwrap().take().unwrap();
        assert!((seen.1 - 1.0).abs() < 1e-9, "one second of audio: {seen:?}");
    }

    #[test]
    fn the_last_word_never_ends_after_the_span() {
        let checked = check(Some(&span(1.0, 1.5006)), "x").unwrap();
        struct Whole;
        impl SegmentAligner for Whole {
            fn align(
                &self,
                _: &[f32],
                segments: &mut [AlignSegment],
            ) -> Result<AlignReport, AlignError> {
                segments[0].words[0].start_s = 0.2;
                segments[0].words[0].end_s = 0.5006;
                Ok(AlignReport {
                    chunks: 1,
                    aligned: 1,
                    fallbacks: 0,
                })
            }
        }
        let words = align_span(&Whole, &vec![0.0; 8_010], &checked).unwrap();
        assert!((words[0].end_s - 1.5006).abs() < 1e-9, "{:?}", words[0]);
    }

    #[test]
    fn a_chunk_the_aligner_could_not_align_is_refused_not_guessed() {
        let checked = check(Some(&span(0.0, 1.0)), "x y").unwrap();
        let mut aligner = Slots::aligned();
        aligner.report = AlignReport {
            chunks: 2,
            aligned: 1,
            fallbacks: 1,
        };
        let error = align_span(&aligner, &[0.0; 16_000], &checked).unwrap_err();
        assert!(
            matches!(error, EngineError::InvalidArgument(_)),
            "{error:?}"
        );
    }

    #[test]
    fn a_device_failure_is_unavailable_and_a_model_failure_internal() {
        let checked = check(Some(&span(0.0, 1.0)), "x").unwrap();
        let device = Broken(AlignError::Device("lost".into()));
        assert!(matches!(
            align_span(&device, &[0.0; 16_000], &checked),
            Err(EngineError::Unavailable(_))
        ));
        let model = Broken(AlignError::Model("bad".into()));
        assert!(matches!(
            align_span(&model, &[0.0; 16_000], &checked),
            Err(EngineError::Internal(_))
        ));
    }

    #[test]
    fn no_audio_is_an_invalid_argument() {
        let checked = check(Some(&span(0.0, 1.0)), "x").unwrap();
        let error = align_span(&Slots::aligned(), &[], &checked).unwrap_err();
        assert!(
            matches!(error, EngineError::InvalidArgument(_)),
            "{error:?}"
        );
    }

    #[test]
    fn a_bad_span_or_text_is_refused_before_any_audio_is_read() {
        let refused = |s: Option<pb::TimeSpan>, text: &str| {
            matches!(
                check(s.as_ref(), text),
                Err(EngineError::InvalidArgument(_))
            )
        };
        assert!(refused(None, "x"));
        assert!(refused(Some(span(2.0, 2.0)), "x"));
        assert!(refused(Some(span(3.0, 2.0)), "x"));
        assert!(refused(Some(span(-1.0, 2.0)), "x"));
        assert!(refused(Some(span(0.0, f64::NAN)), "x"));
        assert!(refused(Some(span(0.0, f64::INFINITY)), "x"));
        assert!(refused(Some(span(0.0, MAX_SPAN_S + 1.0)), "x"));
        assert!(refused(Some(span(0.0, 1.0)), " \n\t "));
        assert!(refused(
            Some(span(0.0, 1.0)),
            &"x".repeat(MAX_TEXT_BYTES + 1)
        ));
        assert!(check(Some(&span(0.0, MAX_SPAN_S)), "x").is_ok());
    }

    #[test]
    fn placeholder_times_are_in_order_inside_the_segment() {
        let tokens = ["a", "longer", "word"].map(str::to_owned);
        let words = spread(&tokens, 3.0);
        let mut at = 0.0;
        for w in &words {
            assert!(
                w.start_s < w.end_s && (w.start_s - at).abs() < 1e-9,
                "{w:?}"
            );
            at = w.end_s;
        }
        assert!((at - 3.0).abs() < 1e-9);
    }
}
