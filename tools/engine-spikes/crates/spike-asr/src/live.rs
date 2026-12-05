//! S6b: engine decoders for the re-decode loop and the concurrent real-time session driver.

use std::sync::Arc;

use scriptrs::TranscriptionScheduler;
use serde_json::{Value, json};
use spike_asr_common::hyp::HypWord;
use spike_asr_common::local_agreement::TimedWord;
use spike_asr_common::redecode::{
    DecodeError, Decoder, SessionOutput, SessionParams, run_session, to_hyp_words,
};
use spike_asr_common::stats::summarize;

use crate::parakeet;

fn timed(words: Vec<HypWord>) -> Vec<TimedWord> {
    words
        .into_iter()
        .filter_map(|w| {
            Some(TimedWord {
                text: w.w,
                start: w.start?,
                end: w.end?,
            })
        })
        .collect()
}

/// Parakeet through the scriptrs scheduler, unmodified: every tick decodes the whole buffer.
pub struct ParakeetDecoder<'a>(pub &'a TranscriptionScheduler);

impl Decoder for ParakeetDecoder<'_> {
    fn decode(&self, audio: &[f32]) -> Result<Vec<TimedWord>, DecodeError> {
        let result = self.0.transcribe(Arc::<[f32]>::from(audio))?;
        Ok(timed(parakeet::words(&result.tokens)))
    }
}

/// Whisper through the ct2rs align-port path on the buffer (at most one 30 s window).
#[cfg(feature = "ct2")]
pub struct WhisperDecoder<'a>(pub &'a crate::whisper_ct2::Ct2Whisper);

#[cfg(feature = "ct2")]
impl Decoder for WhisperDecoder<'_> {
    fn decode(&self, audio: &[f32]) -> Result<Vec<TimedWord>, DecodeError> {
        use crate::whisper_ct2::{DecodeOptions, Timings};
        let mel =
            spike_asr_common::mel::log_mel(audio, self.0.n_mels()).ok_or("buffer too short")?;
        let options = DecodeOptions {
            batch: 1,
            beam: 1,
            without_timestamps: true,
        };
        let words = self
            .0
            .transcribe(&mel, "en", options, &mut Timings::default())?;
        Ok(timed(words))
    }
}

/// One replayed session: where it read and what it produced.
pub struct Replayed {
    /// Session index.
    pub index: usize,
    /// Start of the clip in the source recording, seconds.
    pub offset_s: f64,
    /// Loop output.
    pub output: SessionOutput,
    /// The offline transcript of the same clip, for WER against the committed words.
    pub offline: Vec<HypWord>,
}

/// Replays `sessions` clips concurrently in real time; session `i` starts `i * stride_s` into
/// `source` and runs `seconds` long.
///
/// # Errors
/// The first decoder failure.
pub fn replay(
    decoder: &dyn Decoder,
    source: &[f32],
    sessions: usize,
    seconds: f64,
    stride_s: f64,
    params: &SessionParams,
) -> Result<Vec<Replayed>, DecodeError> {
    let rate = 16_000.0;
    let clips: Vec<(usize, f64, &[f32])> = (0..sessions)
        .map(|i| {
            let offset = i as f64 * stride_s;
            let start = ((offset * rate) as usize).min(source.len());
            let end = (start + (seconds * rate) as usize).min(source.len());
            (i, offset, &source[start..end])
        })
        .collect();
    std::thread::scope(|scope| {
        let handles: Vec<_> = clips
            .iter()
            .map(|(index, offset, clip)| {
                scope.spawn(move || -> Result<Replayed, DecodeError> {
                    let output = run_session(decoder, clip, params)?;
                    let offline = decoder.decode(clip)?;
                    Ok(Replayed {
                        index: *index,
                        offset_s: *offset,
                        output,
                        offline: to_hyp_words(&offline),
                    })
                })
            })
            .collect();
        handles
            .into_iter()
            .map(|h| {
                h.join()
                    .unwrap_or_else(|_| Err("session thread panicked".into()))
            })
            .collect()
    })
}

/// Aggregate of a replay for the result file.
#[must_use]
pub fn summarise(sessions: &[Replayed]) -> Value {
    let partial: Vec<f64> = sessions
        .iter()
        .flat_map(|s| s.output.partial_latency_ms.iter().copied())
        .collect();
    let fin: Vec<f64> = sessions
        .iter()
        .flat_map(|s| s.output.final_latency_ms.iter().copied())
        .collect();
    let duty: Vec<f64> = sessions
        .iter()
        .map(|s| s.output.decode_busy_s / s.output.wall_s.max(f64::EPSILON))
        .collect();
    json!({
        "sessions": sessions.len(),
        "partial_latency_ms": summarize(&partial),
        "final_latency_ms": summarize(&fin),
        "gpu_duty_per_session": summarize(&duty),
        "gpu_duty_total": duty.iter().sum::<f64>(),
        "decodes": sessions.iter().map(|s| s.output.decodes).sum::<usize>(),
        "committed_words": sessions.iter().map(|s| s.output.committed.len()).sum::<usize>(),
    })
}
