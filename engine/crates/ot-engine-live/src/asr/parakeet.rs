//! [`ParakeetDecoder`]: re-decode windows on the engine's existing Parakeet backend.
//!
//! No second model copy and no second runtime: each window is one job of class `Live` on the
//! backend the batch path already loaded (`ot_engine_asr::AsrBackend::submit_shared`), so live
//! shares the weights, the calibration and the word assembly with batch transcription, and the
//! model runner orders live windows above every batch class. A batch of windows (one per
//! session, formed by [`super::oldest::OldestFormer`]) is submitted together, and the backend's
//! own scheduler packs them.
//!
//! Parakeet takes no prompt, so [`DecodeRequest::prompt`] is ignored. Its segment ends are the
//! backend's calibrated segments ([`ot_engine_asr::Segment`]); the commit policy trims at them.

use std::ops::Range;
use std::sync::Arc;

use ot_engine_asr::{
    AsrBackend, AsrError, AsrOptions, Family, LanguageSet, PcmError, PcmRead, Segment, Submission,
    VadOptions, WindowResult, WindowSpec, window_channel,
};
use ot_engine_audio::spool::check_range;
use ot_engine_core::JobCtx;

use super::LanguageCover;
use super::decoder::{DecodeRequest, Decoded, FamilyDecoder, TimedWord};
use crate::error::LiveError;
use crate::protocol::LiveEngineKind;

/// Makes the context of one window's job. Each context needs a fresh job id: the backend keeps
/// a job's results channel for the job's life. Admission, class `Live` and the deadline are the
/// server's to decide.
pub type JobSource = Arc<dyn Fn() -> Result<JobCtx, LiveError> + Send + Sync>;

/// One window's samples as the spool the backend reads.
struct WindowPcm(Vec<i16>);

impl PcmRead for WindowPcm {
    fn watermark(&self) -> u64 {
        self.0.len() as u64
    }

    fn is_complete(&self) -> bool {
        true
    }

    fn read_f32(&self, range: Range<u64>, out: &mut [f32]) -> Result<(), PcmError> {
        let src = self.slice(&range, out.len())?;
        for (o, s) in out.iter_mut().zip(src) {
            *o = f32::from(*s) / 32768.0;
        }
        Ok(())
    }

    fn read_s16(&self, range: Range<u64>, out: &mut [i16]) -> Result<(), PcmError> {
        out.copy_from_slice(self.slice(&range, out.len())?);
        Ok(())
    }
}

impl WindowPcm {
    fn slice(&self, range: &Range<u64>, want: usize) -> Result<&[i16], PcmError> {
        check_range(range, want, self.watermark())?;
        let start = usize::try_from(range.start).unwrap_or(usize::MAX);
        Ok(&self.0[start..start + want])
    }
}

/// Parakeet on the engine's Parakeet backend.
pub struct ParakeetDecoder {
    backend: Arc<dyn AsrBackend>,
    jobs: JobSource,
    model: String,
    max_batch: usize,
}

impl ParakeetDecoder {
    /// Wraps `backend`; `max_batch` is the most windows one `decode` takes (the family's
    /// `live_open_max_batch`).
    ///
    /// # Errors
    ///
    /// [`LiveError::Failed`] when the backend is not a Parakeet model.
    pub fn new(
        backend: Arc<dyn AsrBackend>,
        jobs: JobSource,
        max_batch: usize,
    ) -> Result<Self, LiveError> {
        let d = backend.descriptor();
        if d.family != Family::Parakeet {
            return Err(LiveError::Failed(format!(
                "{} is not a Parakeet model",
                d.engine_id
            )));
        }
        let model = d.engine_id.clone();
        Ok(Self {
            backend,
            jobs,
            model,
            max_batch: max_batch.max(1),
        })
    }

    /// The languages the model transcribes. Parakeet has no language identification, so never
    /// `auto`.
    #[must_use]
    pub fn languages(&self) -> LanguageCover {
        match &self.backend.descriptor().languages {
            LanguageSet::Codes(codes) => LanguageCover::only(codes.iter().cloned()),
            LanguageSet::Named(_) => LanguageCover::only(Vec::<String>::new()),
        }
    }

    fn options(language: &str) -> AsrOptions {
        let primary = language
            .split('-')
            .next()
            .unwrap_or(language)
            .to_lowercase();
        AsrOptions {
            language: (language != "auto").then_some(primary),
            beam: 1,
            // The endpointer already decided what is speech; the window is decoded whole.
            vad: VadOptions {
                enabled: false,
                ..VadOptions::default()
            },
            ..AsrOptions::default()
        }
    }

    fn submit(&self, batch: &[DecodeRequest<'_>]) -> Result<Vec<Option<WindowResult>>, LiveError> {
        let (sink, mut stream) = window_channel(batch.len());
        let mut sent = 0;
        let mut failures: Vec<Option<LiveError>> = batch.iter().map(|_| None).collect();
        for (i, req) in batch.iter().enumerate() {
            let outcome = (self.jobs)().and_then(|ctx| {
                let span = 0..req.samples.len() as u64;
                let spec = WindowSpec {
                    index: u32::try_from(i).unwrap_or(u32::MAX),
                    spans: Vec::from([span]),
                };
                self.backend
                    .submit_shared(
                        &ctx,
                        Arc::new(WindowPcm(req.samples.to_vec())),
                        &Self::options(req.language),
                        Submission {
                            windows: vec![spec],
                            sink: sink.clone(),
                        },
                    )
                    .map_err(|e| failed(&e))
            });
            match outcome {
                Ok(()) => sent += 1,
                Err(e) => failures[i] = Some(e),
            }
        }
        drop(sink);
        let mut results: Vec<Option<WindowResult>> = batch.iter().map(|_| None).collect();
        let mut errors = failures;
        for _ in 0..sent {
            let Some(outcome) = stream.blocking_recv() else {
                break;
            };
            match outcome {
                Ok(r) => {
                    let at = r.index as usize;
                    results[at] = Some(r);
                }
                Err(f) => errors[f.index as usize] = Some(failed(&f.error)),
            }
        }
        match errors.into_iter().flatten().next() {
            Some(e) if results.iter().all(Option::is_none) => Err(e),
            _ => Ok(results),
        }
    }
}

fn failed(e: &AsrError) -> LiveError {
    LiveError::Failed(e.to_string())
}

impl FamilyDecoder for ParakeetDecoder {
    fn kind(&self) -> LiveEngineKind {
        LiveEngineKind::Parakeet
    }

    fn model(&self) -> &str {
        &self.model
    }

    fn word_separator(&self) -> &'static str {
        " "
    }

    fn max_batch(&self) -> usize {
        self.max_batch
    }

    fn decode(&self, batch: &[DecodeRequest<'_>]) -> Vec<Result<Decoded, LiveError>> {
        match self.submit(batch) {
            Ok(results) => results
                .into_iter()
                .map(|r| {
                    r.map(|r| decoded(r.segments.as_slice()))
                        .ok_or_else(|| LiveError::Failed("the window had no answer".to_owned()))
                })
                .collect(),
            Err(e) => batch.iter().map(|_| Err(e.clone())).collect(),
        }
    }
}

/// The backend's segments as the commit policy's input: window-relative words (spans start at
/// sample 0, so the backend's times already are) and where each segment ends.
fn decoded(segments: &[Segment]) -> Decoded {
    let words = segments
        .iter()
        .flat_map(|s| &s.words)
        .map(|w| TimedWord {
            start: w.start_s,
            end: w.end_s,
            text: w.text.trim().to_owned(),
            conf: w.probability,
        })
        .collect();
    Decoded {
        words,
        segment_ends: segments.iter().map(|s| s.end_s).collect(),
    }
}
