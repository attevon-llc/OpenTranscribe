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
use crate::whisper::native::segments::{DecodedWindow, FileTimeline, TimedWindow};
use crate::whisper::native::text::WhisperText;

/// A built window, as [`Build::result`] returns it.
type Built = (u32, Result<WindowResult, AsrError>);

/// The model's text side and each job's timeline (state carried from window to window).
pub(super) struct Results {
    text: Arc<WhisperText>,
    n_mels: usize,
    timelines: HashMap<u64, Timeline>,
}

/// One job's timeline and the windows timed on it that wait for the job's seal to reach the
/// file's timeline (`layout`).
struct Timeline {
    file: FileTimeline,
    held: Vec<Timed>,
}

/// A window timed on the speech timeline, with what its result carries besides its segments.
struct Timed {
    index: u32,
    window: TimedWindow,
    mean_token_confidence: f32,
    stats: WindowStats,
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
    fn result(&mut self, job: &Arc<JobPlan>, d: Delivered<Tag>) -> Vec<Built> {
        match &job.alignatt {
            Some(live) => {
                let index = d.index;
                vec![(index, self.alignatt_result(job, live, d))]
            }
            None => self.window_results(job, d),
        }
    }

    fn forget(&mut self, job: u64) -> Vec<u32> {
        self.timelines
            .remove(&job)
            .map(|t| t.held.iter().map(|w| w.index).collect())
            .unwrap_or_default()
    }
}

impl Results {
    /// Times window `d` and returns every result of its job now complete: none while the job
    /// is open (the window is held), the held windows and this one in order once it is sealed.
    fn window_results(&mut self, job: &Arc<JobPlan>, d: Delivered<Tag>) -> Vec<Built> {
        let index = d.index;
        let timeline = self.timelines.entry(job.id).or_insert_with(|| Timeline {
            file: FileTimeline::unplaced()
                .with_hallucination_silence(job.hallucination_silence_s)
                .with_word_normaliser(job.normaliser),
            held: Vec::new(),
        });
        if !timeline.file.is_placed()
            && let Some((chunks, audio_len_s)) = job.layout().sealed()
        {
            timeline.file.place(chunks, audio_len_s);
        }
        let timed = time_window(&self.text, self.n_mels, &mut timeline.file, job, d);
        let failed = match timed {
            Ok(timed) => {
                timeline.held.push(timed);
                None
            }
            Err(e) => Some((index, Err(e))),
        };
        let mut out = Vec::new();
        if timeline.file.is_placed() {
            let audio_len_s = job.layout().sealed().map_or(0.0, |(_, len)| len);
            for timed in timeline.held.drain(..) {
                out.push((
                    timed.index,
                    restore(&timeline.file, job, timed, audio_len_s),
                ));
            }
        }
        out.extend(failed);
        out
    }
}

/// Window `d` timed on `file`'s speech timeline (`FileTimeline::time`).
#[expect(
    clippy::cast_precision_loss,
    reason = "token counts are far below 2^23"
)]
fn time_window(
    text: &WhisperText,
    n_mels: usize,
    file: &mut FileTimeline,
    job: &Arc<JobPlan>,
    d: Delivered<Tag>,
) -> Result<Timed, AsrError> {
    let decoded = d.result.map_err(|e| AsrError::Backend(e.to_string()))?;
    let alignment = d
        .alignment
        .ok_or_else(|| AsrError::Backend("the window came back without its alignment".into()))?;
    let best = decoded
        .hypotheses
        .first()
        .ok_or_else(|| AsrError::Backend("the window has no hypothesis".into()))?;
    let (offset_s, duration_s) = job.layout().window(d.index);
    let n = best.tokens.len() as f32;
    // faster-whisper: cum_logprob = score * len ^ length_penalty, avg = cum / (len + 1).
    let length_penalty = job.search.length_penalty;
    let avg_logprob = best.score * n.powf(length_penalty) / (n + 1.0);
    let non_finite = alignment.non_finite();
    if non_finite > 0 {
        tracing::warn!(
            job = job.id,
            window = d.index,
            model = %text.manifest().source.repository,
            values = non_finite,
            "the window's alignment matrix has values that are not finite; they count as 0"
        );
    }
    let window = file.time(
        text,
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
    let features_d2h = (n_mels * FRAMES * 2) as u64;
    Ok(Timed {
        index: d.index,
        window,
        mean_token_confidence,
        stats: WindowStats {
            queue_s: d.tag.queued.as_secs_f64(),
            compute_s: d.tag.admitted.elapsed().as_secs_f64(),
            h2d_bytes: d.tag.h2d_bytes,
            d2h_bytes: features_d2h + alignment.d2h_bytes() as u64,
        },
    })
}

/// A timed window's result on the file's timeline, calibrated.
fn restore(
    file: &FileTimeline,
    job: &JobPlan,
    timed: Timed,
    audio_len_s: f64,
) -> Result<WindowResult, AsrError> {
    let segments = file.restore(timed.window)?;
    Ok(WindowResult {
        index: timed.index,
        segments: finish_segments(segments, job.offset_ms, audio_len_s)?,
        language: Some(job.language.clone()),
        mean_token_confidence: timed.mean_token_confidence,
        stats: timed.stats,
        alignatt: None,
    })
}

impl Results {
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
        let (_, duration_s) = job.layout().window(d.index);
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
            segments: finish_segments(
                segments,
                job.offset_ms,
                job.layout().sealed().map_or(0.0, |(_, len)| len),
            )?,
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
