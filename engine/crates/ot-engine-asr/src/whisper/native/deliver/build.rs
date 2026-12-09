//! The host work a finished window needs before it is a result: the DTW word alignment and the
//! segments on the file's timeline for a batch window, AlignAtt's word timing for a live update.

use std::collections::HashMap;
use std::sync::Arc;

use ot_whisper::mel::FRAMES;
use ot_whisper::pipeline::Delivered;

use super::Build;
use crate::calibration::finish_segments;
use crate::error::AsrError;
use crate::types::{WindowResult, WindowStats};
use crate::whisper::native::alignatt::{self, AlignAttJob};
use crate::whisper::native::exec::{JobPlan, Tag};
use crate::whisper::native::filters::normalise_segments;
use crate::whisper::native::segments::{DecodedWindow, FileTimeline};
use crate::whisper::native::text::WhisperText;

/// The model's text side and each job's timeline (state carried from window to window).
pub(super) struct Results {
    text: Arc<WhisperText>,
    n_mels: usize,
    timelines: HashMap<u64, FileTimeline>,
}

impl Results {
    pub(super) fn new(text: Arc<WhisperText>, n_mels: usize) -> Self {
        Self {
            text,
            n_mels,
            timelines: HashMap::new(),
        }
    }
}

impl Build for Results {
    fn result(&mut self, job: &Arc<JobPlan>, d: Delivered<Tag>) -> Result<WindowResult, AsrError> {
        match &job.alignatt {
            Some(live) => self.alignatt_result(job, live, d),
            None => self.window_result(job, d),
        }
    }

    fn forget(&mut self, job: u64) {
        self.timelines.remove(&job);
    }
}

impl Results {
    #[expect(
        clippy::cast_precision_loss,
        reason = "token counts are far below 2^23"
    )]
    fn window_result(
        &mut self,
        job: &Arc<JobPlan>,
        d: Delivered<Tag>,
    ) -> Result<WindowResult, AsrError> {
        let decoded = d.result.map_err(|e| AsrError::Backend(e.to_string()))?;
        let alignment = d.alignment.ok_or_else(|| {
            AsrError::Backend("the window came back without its alignment".into())
        })?;
        let best = decoded
            .hypotheses
            .first()
            .ok_or_else(|| AsrError::Backend("the window has no hypothesis".into()))?;
        let (offset_s, duration_s) = job
            .windows
            .get(d.index as usize)
            .copied()
            .unwrap_or_default();
        let n = best.tokens.len() as f32;
        // faster-whisper: cum_logprob = score * len ^ length_penalty, avg = cum / (len + 1).
        let length_penalty = job.search.length_penalty;
        let avg_logprob = best.score * n.powf(length_penalty) / (n + 1.0);
        let non_finite = alignment.non_finite();
        if non_finite > 0 {
            tracing::warn!(
                job = job.id,
                window = d.index,
                model = %self.text.manifest().source.repository,
                values = non_finite,
                "the window's alignment matrix has values that are not finite; they count as 0"
            );
        }
        let timeline = self.timelines.entry(job.id).or_insert_with(|| {
            FileTimeline::new(&job.chunks, job.audio_len_s)
                .with_hallucination_silence(job.hallucination_silence_s)
                .with_word_normaliser(job.normaliser)
        });
        let segments = timeline.window(
            &self.text,
            &job.language.code,
            &DecodedWindow {
                tokens: &best.tokens,
                alignment: &alignment,
                offset_s,
                duration_s,
                avg_logprob,
                no_speech_prob: decoded.no_speech_prob,
            },
        )?;
        let probs = &alignment.text_token_probs;
        let mean_token_confidence = if probs.is_empty() {
            0.0
        } else {
            probs.iter().sum::<f32>() / probs.len() as f32
        };
        let features_d2h = (self.n_mels * FRAMES * 2) as u64;
        Ok(WindowResult {
            index: d.index,
            segments: finish_segments(segments, job.offset_ms, job.audio_len_s)?,
            language: Some(job.language.clone()),
            mean_token_confidence,
            stats: WindowStats {
                queue_s: d.tag.queued.as_secs_f64(),
                compute_s: d.tag.admitted.elapsed().as_secs_f64(),
                h2d_bytes: d.tag.h2d_bytes,
                d2h_bytes: features_d2h + alignment.d2h_bytes() as u64,
            },
            alignatt: None,
        })
    }

    /// The result of a live AlignAtt update: the words of the tokens the policy kept, timed by
    /// the attention the row captured ([`alignatt::result`]).
    fn alignatt_result(
        &self,
        job: &Arc<JobPlan>,
        live: &AlignAttJob,
        d: Delivered<Tag>,
    ) -> Result<WindowResult, AsrError> {
        let decoded = d.result.map_err(|e| AsrError::Backend(e.to_string()))?;
        let capture = d.capture.ok_or_else(|| {
            AsrError::Backend("the update came back without its attention".into())
        })?;
        let (_, duration_s) = job
            .windows
            .get(d.index as usize)
            .copied()
            .unwrap_or_default();
        #[expect(
            clippy::cast_possible_truncation,
            clippy::cast_sign_loss,
            reason = "at most 30 s of samples"
        )]
        let samples = (duration_s * 16_000.0).round() as usize;
        let update = alignatt::Update {
            job: live,
            prompt: &job.prompt.tokens,
            language: &job.language.code,
            samples,
        };
        let (mut segments, outcome) = alignatt::result(&self.text, &update, &decoded, &capture)?;
        normalise_segments(job.normaliser, &mut segments);
        let mean_token_confidence = segments
            .first()
            .and_then(|s| s.words.first())
            .map_or(0.0, |w| w.probability);
        let features_d2h = (self.n_mels * FRAMES * 2) as u64;
        Ok(WindowResult {
            index: d.index,
            segments: finish_segments(segments, job.offset_ms, job.audio_len_s)?,
            language: Some(job.language.clone()),
            mean_token_confidence,
            stats: WindowStats {
                queue_s: d.tag.queued.as_secs_f64(),
                compute_s: d.tag.admitted.elapsed().as_secs_f64(),
                h2d_bytes: d.tag.h2d_bytes,
                d2h_bytes: features_d2h + capture.d2h_bytes() as u64,
            },
            alignatt: Some(outcome),
        })
    }
}
