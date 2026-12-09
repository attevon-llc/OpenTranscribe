//! Results leave the device thread: the executor hands each check's finished windows, in each
//! job's window order, to one delivery thread, which runs the host work a result needs (the
//! DTW word alignment, the segments on the file's timeline, AlignAtt's word timing) and sends it
//! to the job's sink. The device thread goes back to the lane at once, so the next step graphs
//! are queued while a window is turned into words, and a job whose reader is slow holds back
//! only the results behind it, not the card (plan GS-W step W3).
//!
//! One thread, fed in check order, keeps each job's results in window order and each job's
//! [`FileTimeline`] (state carried from window to window) on one thread. The channel is
//! bounded: when the delivery thread falls that far behind, the device thread waits.

use std::collections::HashMap;
use std::sync::Arc;
use std::sync::mpsc::{Receiver, SyncSender, sync_channel};
use std::thread::JoinHandle;

use ot_whisper::mel::FRAMES;
use ot_whisper::pipeline::Delivered;

use super::alignatt::{self, AlignAttJob};
use super::exec::{JobPlan, Tag};
use super::segments::{DecodedWindow, FileTimeline};
use super::text::WhisperText;
use crate::backend::{WindowFailure, WindowOutcome};
use crate::calibration::finish_segments;
use crate::error::AsrError;
use crate::types::{WindowResult, WindowStats};

/// Checks' worth of results the delivery thread may fall behind before the device thread waits.
const BACKLOG: usize = 256;

/// The delivery thread and the channel into it. Dropping it delivers what was handed over,
/// then joins the thread.
#[derive(Debug)]
pub(super) struct Deliverer {
    tx: Option<SyncSender<Vec<Delivered<Tag>>>>,
    thread: Option<JoinHandle<()>>,
}

impl Deliverer {
    /// Starts the delivery thread of a model whose features have `n_mels` bins.
    ///
    /// # Errors
    ///
    /// The OS refused the thread.
    pub(super) fn spawn(text: Arc<WhisperText>, n_mels: usize) -> std::io::Result<Self> {
        let (tx, rx) = sync_channel(BACKLOG);
        let mut delivery = Delivery {
            text,
            n_mels,
            timelines: HashMap::new(),
        };
        let thread = std::thread::Builder::new()
            .name("ot-whisper-deliver".into())
            .spawn(move || delivery.run(&rx))?;
        Ok(Self {
            tx: Some(tx),
            thread: Some(thread),
        })
    }

    /// Hands `batch` (each job's results in window order) to the delivery thread; waits while
    /// [`BACKLOG`] batches are ahead of it.
    pub(super) fn send(&self, batch: Vec<Delivered<Tag>>) {
        let Some(tx) = &self.tx else {
            return;
        };
        if tx.send(batch).is_err() {
            // The thread ended early (a panic, reported by its join): the batch's jobs lose
            // these results and their streams end short.
            tracing::error!("the native Whisper delivery thread has stopped; results are lost");
        }
    }
}

impl Drop for Deliverer {
    fn drop(&mut self) {
        drop(self.tx.take());
        if let Some(thread) = self.thread.take()
            && thread.join().is_err()
        {
            tracing::error!("the native Whisper delivery thread panicked");
        }
    }
}

/// What the delivery thread holds: the model's text side and each job's timeline.
struct Delivery {
    text: Arc<WhisperText>,
    n_mels: usize,
    timelines: HashMap<u64, FileTimeline>,
}

impl Delivery {
    fn run(&mut self, rx: &Receiver<Vec<Delivered<Tag>>>) {
        for batch in rx {
            for d in batch {
                let job = Arc::clone(&d.tag.job);
                let outcome = self.outcome(&job, d);
                if !job.cancel.is_cancelled() {
                    // The receiver is gone when the job ended; the result has no reader then.
                    let _ = job.sink.blocking_send(outcome);
                }
            }
        }
    }

    fn outcome(&mut self, job: &Arc<JobPlan>, d: Delivered<Tag>) -> WindowOutcome {
        let index = d.index;
        let last = index == job.last_index();
        let result = self.window_result(job, d);
        if last {
            self.timelines.remove(&job.id);
        }
        result.map_err(|error| WindowFailure { index, error })
    }

    #[expect(
        clippy::cast_precision_loss,
        reason = "token counts are far below 2^23"
    )]
    fn window_result(
        &mut self,
        job: &Arc<JobPlan>,
        d: Delivered<Tag>,
    ) -> Result<WindowResult, AsrError> {
        if let Some(live) = &job.alignatt {
            return self.alignatt_result(job, live, d);
        }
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
        let (segments, outcome) = alignatt::result(&self.text, &update, &decoded, &capture)?;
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
