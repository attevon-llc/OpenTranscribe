//! The aligner: a CTC model over each chunk of a transcript, its words re-timed in place
//! (`docs/design/v080_alignment_flag_plan.md` sections 2.2-2.4).

use ot_encoder::audio::AudioBatch;
use ot_encoder::head::Head;
use ot_encoder::{AudioBackend, EncoderError, Output};
use thiserror::Error;

use crate::chunk::{Chunk, chunks};
use crate::ctc::{Emissions, forced_align, token_spans};
use crate::text::{Vocabulary, targets};

/// The longest chunk the aligner accepts as a setting, seconds: the encoder's clip limit
/// (`ot_encoder::audio::MAX_CLIP_SECONDS`).
pub const MAX_CHUNK_SECONDS: f64 = ot_encoder::audio::MAX_CLIP_SECONDS as f64;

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
    /// # Errors
    ///
    /// [`AlignError::Device`] when the device fails; nothing else stops the pass.
    pub fn align(
        &self,
        pcm: &[f32],
        segments: &mut [AlignSegment],
    ) -> Result<AlignReport, AlignError> {
        let mut report = AlignReport::default();
        for seg in segments.iter_mut() {
            let times: Vec<(f64, f64)> = seg.words.iter().map(|w| (w.start_s, w.end_s)).collect();
            for chunk in chunks(seg.start_s, seg.end_s, &times, self.max_chunk_s) {
                report.chunks += 1;
                if self.chunk(pcm, &chunk, &mut seg.words[chunk.words.clone()])? {
                    report.aligned += 1;
                } else {
                    report.fallbacks += 1;
                }
            }
        }
        Ok(report)
    }

    /// One chunk: `Ok(true)` when its words were re-timed.
    fn chunk(
        &self,
        pcm: &[f32],
        chunk: &Chunk,
        words: &mut [AlignWord],
    ) -> Result<bool, AlignError> {
        let at = |s: f64| ((s * self.sample_rate).round().max(0.0) as usize).min(pcm.len());
        let (a, b) = (at(chunk.start_s), at(chunk.end_s));
        let samples = b.saturating_sub(a);
        if samples < self.min_samples || samples > self.max_samples {
            return Ok(false);
        }
        let texts: Vec<&str> = words.iter().map(|w| w.text.as_str()).collect();
        let tg = targets(&texts, &self.vocab);
        let logits = match self.backend.run(&AudioBatch::new(&[&pcm[a..b]])) {
            Ok(Output::Frames { logits, .. }) => logits,
            Ok(_) => return Err(AlignError::Model("the model returned no frames".into())),
            Err(EncoderError::Device(m)) => return Err(AlignError::Device(m)),
            Err(_) => return Ok(false),
        };
        let Ok(mut emissions) = Emissions::log_softmax(&logits, self.width) else {
            return Ok(false);
        };
        if tg.has_wildcard(&self.vocab) {
            emissions = emissions.with_wildcard(self.vocab.blank());
        }
        let Ok(path) = forced_align(&emissions, &tg.ids, self.vocab.blank()) else {
            return Ok(false);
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
            return Ok(false);
        }
        for (word, (start, end)) in words.iter_mut().zip(bounds.into_iter().flatten()) {
            word.start_s = time(start);
            word.end_s = time(end);
        }
        Ok(true)
    }
}

/// WhisperX rounds aligned times to the millisecond (`round(x, 3)`).
fn round_ms(s: f64) -> f64 {
    (s * 1000.0).round() / 1000.0
}
