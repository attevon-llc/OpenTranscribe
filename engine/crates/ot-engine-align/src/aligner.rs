//! The aligner: a CTC model over each chunk of a transcript, its words re-timed in place.

use std::ops::Range;

use ot_encoder::audio::{AudioBatch, AudioDims};
use ot_encoder::head::Head;
use ot_encoder::{AudioBackend, EncoderError, Output};
use thiserror::Error;

use crate::chunk::{Chunk, chunks};
use crate::ctc::{Emissions, forced_align, token_spans};
use crate::text::{Vocabulary, targets};

/// The longest chunk the aligner accepts as a setting, seconds: the encoder's clip limit
/// (`ot_encoder::audio::MAX_CLIP_SECONDS`).
pub(crate) const MAX_CHUNK_SECONDS: f64 = ot_encoder::audio::MAX_CLIP_SECONDS as f64;

/// Chunks sent to the model in one call: the encoder's largest pass. The model groups them by
/// length bucket itself.
const BATCH_CHUNKS: usize = 16;

/// A chunk waiting for the model.
struct Pending {
    /// Its segment.
    segment: usize,
    /// The chunk, with the words of the segment it holds.
    chunk: Chunk,
    /// Its samples of the file.
    range: Range<usize>,
}

/// A word to re-time: its text as the recogniser wrote it and its times, seconds on the file.
#[derive(Debug, Clone, PartialEq)]
pub struct AlignWord {
    /// The word, leading space and punctuation kept.
    pub text: String,
    /// Start, seconds.
    pub start_s: f64,
    /// End, seconds.
    pub end_s: f64,
}

/// A segment's bounds and its words.
#[derive(Debug, Clone, PartialEq)]
pub struct AlignSegment {
    /// Start, seconds.
    pub start_s: f64,
    /// End, seconds.
    pub end_s: f64,
    /// The words, in order.
    pub words: Vec<AlignWord>,
}

/// What a pass did.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct AlignReport {
    /// Chunks looked at.
    pub chunks: usize,
    /// Chunks whose words were re-timed.
    pub aligned: usize,
    /// Chunks left with the recogniser's times (too short, too long, too many targets).
    pub fallbacks: usize,
}

/// Why alignment failed as a whole.
#[derive(Debug, Error)]
pub enum AlignError {
    /// The model is not a CTC model at this sampling rate.
    #[error("the alignment model: {0}")]
    Model(String),
    /// The device failed: the job must not hide a broken card.
    #[error("the alignment model's device failed: {0}")]
    Device(String),
}

impl AlignError {
    /// Whether the device refused an allocation: a load that may succeed once other models give
    /// memory back, where any other device error is a fault.
    #[must_use]
    pub fn is_out_of_memory(&self) -> bool {
        matches!(self, Self::Device(m) if ot_encoder::error::out_of_memory(m))
    }
}

/// A loaded CTC model and the chunk limit.
pub struct Aligner {
    backend: Box<dyn AudioBackend>,
    vocab: Vocabulary,
    audio: AudioDims,
    width: usize,
    sample_rate: f64,
    min_samples: usize,
    max_samples: usize,
    max_chunk_s: f64,
}

impl std::fmt::Debug for Aligner {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Aligner")
            .field("vocab", &self.vocab)
            .field("max_chunk_s", &self.max_chunk_s)
            .finish_non_exhaustive()
    }
}

impl Aligner {
    /// The aligner over `backend`, which must hold a CTC model, cutting segments into chunks of
    /// at most `max_chunk_s` seconds.
    ///
    /// # Errors
    ///
    /// [`AlignError::Model`] for a model without a CTC head or front end, or a limit outside
    /// `(0, MAX_CHUNK_SECONDS]`.
    pub fn new(backend: Box<dyn AudioBackend>, max_chunk_s: f64) -> Result<Self, AlignError> {
        let manifest = backend.manifest();
        let audio = manifest
            .audio
            .as_ref()
            .ok_or_else(|| AlignError::Model("not an audio model".into()))?;
        let Head::Ctc { vocab, blank } = &manifest.head else {
            return Err(AlignError::Model("no CTC head".into()));
        };
        if !(max_chunk_s > 0.0 && max_chunk_s <= MAX_CHUNK_SECONDS) {
            return Err(AlignError::Model(format!(
                "a chunk limit of {max_chunk_s} s (0 to {MAX_CHUNK_SECONDS})"
            )));
        }
        Ok(Self {
            vocab: Vocabulary::new(vocab, *blank),
            audio: audio.clone(),
            width: vocab.len(),
            sample_rate: f64::from(audio.sampling_rate),
            min_samples: audio.min_samples(),
            max_samples: manifest.max_seq_length,
            max_chunk_s,
            backend,
        })
    }

    /// The model's sampling rate, Hz.
    #[must_use]
    pub const fn sample_rate(&self) -> f64 {
        self.sample_rate
    }

    /// Re-times the words of every segment from `pcm` (mono, at [`Self::sample_rate`], the whole
    /// file). A chunk that cannot be aligned keeps its words' times.
    ///
    /// The chunks that fit the model go to it 16 (`BATCH_CHUNKS`) at a time, so the device runs the
    /// clips of one length bucket together; each chunk's words come out as they would from a pass
    /// of their own.
    ///
    /// # Errors
    ///
    /// [`AlignError::Device`] when the device fails; nothing else stops the pass.
    pub fn align(
        &self,
        pcm: &[f32],
        segments: &mut [AlignSegment],
    ) -> Result<AlignReport, AlignError> {
        let mut report = AlignReport::default();
        let mut pending: Vec<Pending> = Vec::with_capacity(BATCH_CHUNKS);
        for index in 0..segments.len() {
            let seg = &segments[index];
            let times: Vec<(f64, f64)> = seg.words.iter().map(|w| (w.start_s, w.end_s)).collect();
            for chunk in chunks(seg.start_s, seg.end_s, &times, self.max_chunk_s) {
                report.chunks += 1;
                match self.samples_of(pcm, &chunk) {
                    Some(range) => pending.push(Pending {
                        segment: index,
                        chunk,
                        range,
                    }),
                    None => report.fallbacks += 1,
                }
                if pending.len() == BATCH_CHUNKS {
                    self.flush(pcm, &mut pending, segments, &mut report)?;
                }
            }
        }
        self.flush(pcm, &mut pending, segments, &mut report)?;
        Ok(report)
    }

    /// The samples of `chunk`, when the model takes a clip of that length.
    fn samples_of(&self, pcm: &[f32], chunk: &Chunk) -> Option<Range<usize>> {
        let at = |s: f64| ((s * self.sample_rate).round().max(0.0) as usize).min(pcm.len());
        let (a, b) = (at(chunk.start_s), at(chunk.end_s));
        let samples = b.saturating_sub(a);
        (self.min_samples..=self.max_samples)
            .contains(&samples)
            .then_some(a..b)
    }

    /// The model's frame logits of each pending chunk, `None` for one it cannot take.
    ///
    /// A batch the model refuses for a reason about its clips (not the device) is run again one
    /// clip at a time, so a bad chunk costs only itself, as it did before batching.
    fn emissions_of(
        &self,
        pcm: &[f32],
        pending: &[Pending],
    ) -> Result<Vec<Option<Vec<f32>>>, AlignError> {
        let clips: Vec<&[f32]> = pending.iter().map(|p| &pcm[p.range.clone()]).collect();
        match self.logits(&clips)? {
            Some(rows) => Ok(rows.into_iter().map(Some).collect()),
            None if clips.len() > 1 => clips
                .iter()
                .map(|clip| Ok(self.logits(&[clip])?.and_then(|mut rows| rows.pop())))
                .collect(),
            None => Ok(vec![None]),
        }
    }

    /// One model call over `clips`: each clip's `[frames][vocab]` logits, `None` when the model
    /// refuses the clips themselves.
    fn logits(&self, clips: &[&[f32]]) -> Result<Option<Vec<Vec<f32>>>, AlignError> {
        let logits = match self.backend.run(&AudioBatch::new(clips)) {
            Ok(Output::Frames { logits, .. }) => logits,
            Ok(_) => return Err(AlignError::Model("the model returned no frames".into())),
            Err(EncoderError::Device(m)) => return Err(AlignError::Device(m)),
            Err(_) => return Ok(None),
        };
        let mut rest = &logits[..];
        let mut rows = Vec::with_capacity(clips.len());
        for clip in clips {
            let Some((row, tail)) =
                rest.split_at_checked(self.audio.frames(clip.len()) * self.width)
            else {
                return Err(AlignError::Model("fewer frames than the clips hold".into()));
            };
            rows.push(row.to_vec());
            rest = tail;
        }
        Ok(Some(rows))
    }

    /// Runs and places every pending chunk, then empties the list.
    fn flush(
        &self,
        pcm: &[f32],
        pending: &mut Vec<Pending>,
        segments: &mut [AlignSegment],
        report: &mut AlignReport,
    ) -> Result<(), AlignError> {
        if pending.is_empty() {
            return Ok(());
        }
        let emissions = self.emissions_of(pcm, pending)?;
        for (job, logits) in pending.drain(..).zip(emissions) {
            let words = &mut segments[job.segment].words[job.chunk.words.clone()];
            let samples = job.range.len();
            if logits.is_some_and(|l| self.place(&l, &job.chunk, samples, words)) {
                report.aligned += 1;
            } else {
                report.fallbacks += 1;
            }
        }
        Ok(())
    }

    /// Re-times `words` from the model's `logits` for one chunk: whether it did.
    fn place(
        &self,
        logits: &[f32],
        chunk: &Chunk,
        samples: usize,
        words: &mut [AlignWord],
    ) -> bool {
        let texts: Vec<&str> = words.iter().map(|w| w.text.as_str()).collect();
        let tg = targets(&texts, &self.vocab);
        let Ok(mut emissions) = Emissions::log_softmax(logits, self.width) else {
            return false;
        };
        if tg.has_wildcard(&self.vocab) {
            emissions = emissions.with_wildcard(self.vocab.blank());
        }
        let Ok(path) = forced_align(&emissions, &tg.ids, self.vocab.blank()) else {
            return false;
        };
        // seconds per frame: the tutorial's `waveform.size(1) / num_frames / sample_rate`
        let ratio = samples as f64 / emissions.frames() as f64 / self.sample_rate;
        let time = |frame: usize| round_ms(chunk.start_s + frame as f64 * ratio);
        let mut bounds: Vec<Option<(usize, usize)>> = vec![None; words.len()];
        for span in token_spans(&path) {
            if let Some(w) = tg.word[span.target] {
                let b = bounds[w].get_or_insert((span.start, span.end));
                b.1 = span.end;
            }
        }
        // Every word has a target and every target a span; a gap would be a bug in either.
        if bounds.iter().any(Option::is_none) {
            return false;
        }
        for (word, (start, end)) in words.iter_mut().zip(bounds.into_iter().flatten()) {
            word.start_s = time(start);
            word.end_s = time(end);
        }
        true
    }
}

/// WhisperX rounds aligned times to the millisecond (`round(x, 3)`).
fn round_ms(s: f64) -> f64 {
    (s * 1000.0).round() / 1000.0
}
