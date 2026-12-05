//! The S6b live re-decode loop, engine-agnostic: replay audio in hops, re-decode the growing
//! buffer with an offline decoder, commit words by LocalAgreement-2, finalise at an endpoint.
//!
//! The decoder is a trait so the loop is unit-tested with a fake; the bins plug in scriptrs
//! Parakeet and ct2rs Whisper. Latencies are in milliseconds:
//! - partial: audio time at which a word was committed (hop position plus decode lag) minus the
//!   word's end;
//! - final: decode lag of the tick that detected the endpoint.

use std::time::{Duration, Instant};

use crate::audio::SAMPLE_RATE;
use crate::endpoint::Endpointer;
use crate::hyp::HypWord;
use crate::local_agreement::{LocalAgreement, TimedWord};

/// A decoder failure, boxed so any engine's error fits.
pub type DecodeError = Box<dyn std::error::Error + Send + Sync>;

/// Offline decoder over an audio buffer; word times are relative to the buffer start.
pub trait Decoder: Sync {
    /// Transcribes `audio` (16 kHz mono).
    ///
    /// # Errors
    /// Engine failure.
    fn decode(&self, audio: &[f32]) -> Result<Vec<TimedWord>, DecodeError>;
}

/// Loop parameters.
#[derive(Debug, Clone, Copy)]
pub struct SessionParams {
    /// Seconds of audio per hop (0.32 for Parakeet, 1.0 for Whisper in the plan).
    pub hop_s: f64,
    /// Quiet time that ends an utterance (0.6 in the plan).
    pub endpoint_silence_s: f64,
    /// Energy threshold of the endpointer, dBFS.
    pub endpoint_db: f32,
    /// Buffer length above which it is trimmed to the last committed word.
    pub max_buffer_s: f64,
    /// Sleep so audio arrives in real time (the measurement mode); off for tests.
    pub paced: bool,
}

/// What one replayed session produced.
#[derive(Debug, Clone, Default)]
pub struct SessionOutput {
    /// Committed words in order, absolute times.
    pub committed: Vec<TimedWord>,
    /// Partial latency of every committed word, ms.
    pub partial_latency_ms: Vec<f64>,
    /// Final latency of every endpoint, ms.
    pub final_latency_ms: Vec<f64>,
    /// Seconds spent inside `decode` (the session's GPU duty numerator).
    pub decode_busy_s: f64,
    /// Wall seconds of the replay.
    pub wall_s: f64,
    /// Decode calls made.
    pub decodes: usize,
}

const MIN_DECODE_S: f64 = 0.3;

/// Committed words as parity-hypothesis words.
#[must_use]
pub fn to_hyp_words(words: &[TimedWord]) -> Vec<HypWord> {
    words
        .iter()
        .map(|w| HypWord {
            w: w.text.clone(),
            start: Some(w.start),
            end: Some(w.end),
            speaker: None,
            p: None,
        })
        .collect()
}

fn shift(words: Vec<TimedWord>, by: f64) -> Vec<TimedWord> {
    words
        .into_iter()
        .map(|w| TimedWord {
            start: w.start + by,
            end: w.end + by,
            ..w
        })
        .collect()
}

/// Replays `audio` through the re-decode loop.
///
/// # Errors
/// The first decoder failure.
pub fn run_session(
    decoder: &dyn Decoder,
    audio: &[f32],
    params: &SessionParams,
) -> Result<SessionOutput, DecodeError> {
    let rate = f64::from(SAMPLE_RATE);
    let hop = (params.hop_s * rate) as usize;
    let mut out = SessionOutput::default();
    let mut agreement = LocalAgreement::new();
    let mut endpointer = Endpointer::new(params.endpoint_db, params.endpoint_silence_s);
    let (mut buffer_start, mut pos) = (0usize, 0usize);
    let started = Instant::now();
    while pos < audio.len() {
        let end = (pos + hop).min(audio.len());
        let ended = endpointer.update(&audio[pos..end]);
        pos = end;
        let now_audio_s = pos as f64 / rate;
        if params.paced {
            let due = Duration::from_secs_f64(now_audio_s);
            if let Some(wait) = due.checked_sub(started.elapsed()) {
                std::thread::sleep(wait);
            }
        }
        let buffer_s = (pos - buffer_start) as f64 / rate;
        if !(endpointer.has_speech() || ended) || buffer_s < MIN_DECODE_S {
            continue;
        }
        let tick = Instant::now();
        let words = decoder.decode(&audio[buffer_start..pos])?;
        let decode_s = tick.elapsed().as_secs_f64();
        out.decode_busy_s += decode_s;
        out.decodes += 1;
        let lag_s = if params.paced {
            (started.elapsed().as_secs_f64() - now_audio_s).max(0.0)
        } else {
            decode_s
        };
        agreement.insert(&shift(words, buffer_start as f64 / rate));
        let mut committed = agreement.flush();
        if ended {
            committed.extend(agreement.finish());
            out.final_latency_ms.push(lag_s * 1e3);
        }
        for word in committed {
            out.partial_latency_ms
                .push(((now_audio_s + lag_s) - word.end) * 1e3);
            out.committed.push(word);
        }
        if ended {
            agreement = LocalAgreement::new();
            buffer_start = pos;
        } else if buffer_s > params.max_buffer_s {
            let cut = ((agreement.last_committed_time() * rate) as usize).clamp(buffer_start, pos);
            agreement.forget_committed_before(cut as f64 / rate);
            buffer_start = cut;
        }
    }
    for word in agreement.finish() {
        out.committed.push(word);
    }
    out.wall_s = started.elapsed().as_secs_f64();
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Words every 0.5 s over the buffer, each only once 0.3 s of it has passed, so the newest
    /// word is always tentative.
    struct Fake;

    impl Decoder for Fake {
        fn decode(&self, audio: &[f32]) -> Result<Vec<TimedWord>, DecodeError> {
            let seconds = audio.len() as f64 / f64::from(SAMPLE_RATE);
            let n = ((seconds - 0.3) / 0.5).floor().max(0.0) as usize;
            Ok((0..n)
                .map(|k| TimedWord {
                    text: format!("w{k}"),
                    start: k as f64 * 0.5,
                    end: k as f64 * 0.5 + 0.4,
                })
                .collect())
        }
    }

    struct Failing;

    impl Decoder for Failing {
        fn decode(&self, _: &[f32]) -> Result<Vec<TimedWord>, DecodeError> {
            Err("boom".into())
        }
    }

    fn params() -> SessionParams {
        SessionParams {
            hop_s: 0.32,
            endpoint_silence_s: 0.6,
            endpoint_db: -45.0,
            max_buffer_s: 15.0,
            paced: false,
        }
    }

    fn tone(seconds: f64) -> Vec<f32> {
        (0..(seconds * 16_000.0) as usize)
            .map(|i| 0.3 * (i as f32 * 0.2).sin())
            .collect()
    }

    #[test]
    fn an_utterance_is_committed_progressively_and_finalised_at_the_endpoint() {
        let mut audio = tone(3.0);
        audio.extend(vec![0.0; 16_000]);
        let out = run_session(&Fake, &audio, &params()).unwrap();
        let texts: Vec<&str> = out.committed.iter().map(|w| w.text.as_str()).collect();
        // the endpoint fires on the hop that ends at 3.84 s, where the fake has seven words
        assert_eq!(texts, ["w0", "w1", "w2", "w3", "w4", "w5", "w6"]);
        assert!(out.committed.windows(2).all(|p| p[0].end <= p[1].start));
        assert_eq!(out.final_latency_ms.len(), 1, "one endpoint");
        assert_eq!(out.partial_latency_ms.len(), out.committed.len());
        assert!(out.partial_latency_ms.iter().all(|l| *l > 0.0));
        assert!(out.decodes > 3 && out.decode_busy_s >= 0.0);
    }

    #[test]
    fn the_buffer_restarts_after_an_endpoint_so_a_second_utterance_gets_absolute_times() {
        let mut audio = tone(2.0);
        audio.extend(vec![0.0; 16_000]);
        audio.extend(tone(2.0));
        audio.extend(vec![0.0; 16_000]);
        let out = run_session(&Fake, &audio, &params()).unwrap();
        assert_eq!(out.final_latency_ms.len(), 2);
        let second_start = out
            .committed
            .iter()
            .rev()
            .find(|w| w.text == "w0")
            .unwrap()
            .start;
        assert!(
            second_start > 2.5,
            "second utterance starts after the first: {second_start}"
        );
    }

    #[test]
    fn silence_alone_never_calls_the_decoder() {
        let out = run_session(&Failing, &vec![0.0; 32_000], &params()).unwrap();
        assert_eq!(out.decodes, 0);
        assert!(out.committed.is_empty());
    }

    #[test]
    fn a_decoder_failure_surfaces() {
        assert!(run_session(&Failing, &tone(1.0), &params()).is_err());
    }
}
