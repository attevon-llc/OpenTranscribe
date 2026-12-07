//! [`EndpointSpeech`]: the [`SpeechSource`] of a re-decode session, the shared endpointer over a
//! Silero model.
//!
//! Each poll turns the audio that arrived since the last one into 512-sample frames, takes one
//! speech probability per frame from the [`VadModel`] and feeds them to the [`Endpointer`]
//! ([`ot_engine_vad::endpoint`]: Silero's `VADIterator` plus sherpa-onnx's three endpoint rules).
//! What it reports is the *raw* VAD start (padded by `speech_pad_ms`, never the pre-roll: a
//! window adds its own, [`super::window::RedecodeConfig::preroll_s`]) and the end of the speech;
//! when rule 3 cuts a long utterance while speech goes on, an end and a new start at the same
//! sample.
//!
//! "Something was decoded" (what rule 2 needs) is read as "the VAD has been in speech since this
//! utterance began": the source cannot see the recogniser, and an utterance that began on speech
//! has words to decode. Rules 1 and 2 outside speech end nothing and are ignored.
//!
//! The model is CPU-bound and blocking (`ot-engine-vad`); one poll runs it over the one or two
//! frames a 40 ms socket frame carries. A poll never reports two starts or two ends: when the
//! audio since the last poll holds a second one (after a stall), the remaining frames wait for
//! the next poll. Audio the ring overwrote before it was read ends an open utterance there and
//! restarts the endpointer after the gap.

use std::collections::VecDeque;

use ot_engine_vad::endpoint::{EndpointConfig, Endpointer, VadEvent};
use ot_engine_vad::{FRAME_SAMPLES, VadModel};

use super::redecode::SpeechSource;
use super::window::SpeechPoll;
use crate::clock::SessionTime;
use crate::error::LiveError;
use crate::ring::PcmRing;

const FRAME: usize = FRAME_SAMPLES as usize;

/// The endpointer over one session's ring.
pub struct EndpointSpeech<M> {
    model: M,
    config: EndpointConfig,
    endpointer: Endpointer,
    /// The ring index of the endpointer's sample 0: 0 until a gap in the ring restarts it.
    origin: u64,
    /// First ring sample not yet given to the model: `origin` plus whole frames.
    next: u64,
    /// Probabilities the model answered that the endpointer has not consumed.
    pending: VecDeque<f32>,
    speaking: bool,
    failed: bool,
}

impl<M> std::fmt::Debug for EndpointSpeech<M> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("EndpointSpeech")
            .field("config", &self.config)
            .field("endpointer", &self.endpointer)
            .field("origin", &self.origin)
            .field("next", &self.next)
            .field("pending", &self.pending.len())
            .field("speaking", &self.speaking)
            .field("failed", &self.failed)
            .finish_non_exhaustive()
    }
}

impl<M: VadModel> EndpointSpeech<M> {
    /// A source at sample 0.
    ///
    /// # Errors
    ///
    /// [`LiveError::Failed`] when `config` does not validate.
    pub fn new(model: M, config: &EndpointConfig) -> Result<Self, LiveError> {
        Ok(Self {
            model,
            config: *config,
            endpointer: endpointer(config)?,
            origin: 0,
            next: 0,
            pending: VecDeque::new(),
            speaking: false,
            failed: false,
        })
    }

    /// The ring dropped audio before it was read: the endpointer starts over after the gap, and
    /// an utterance that was open ended where the gap began.
    fn restart_at(&mut self, gap: u64, resume: u64) -> SpeechPoll {
        let mut poll = SpeechPoll::default();
        if self.speaking {
            poll.ended_at = Some(SessionTime(gap));
        }
        if let Ok(fresh) = endpointer(&self.config) {
            self.endpointer = fresh;
        }
        self.model.reset();
        self.pending.clear();
        self.speaking = false;
        self.origin = resume;
        self.next = resume;
        poll
    }

    /// Runs the model over the whole frames that arrived since the last poll.
    fn feed(&mut self, samples: &[i16]) {
        let whole = samples.len() / FRAME * FRAME;
        if whole == 0 {
            return;
        }
        let pcm: Vec<f32> = samples[..whole]
            .iter()
            .map(|s| f32::from(*s) / 32_768.0)
            .collect();
        match self.model.push(&pcm) {
            Ok(probs) => {
                self.pending.extend(probs.iter().copied());
                self.next += whole as u64;
            }
            Err(e) => {
                self.failed = true;
                tracing::warn!(error = %e, "live voice activity failed; the session has no captions");
            }
        }
    }

    /// Hands pending probabilities to the endpointer until `poll` would hold a second event of a
    /// kind it already holds.
    fn consume(&mut self, mut poll: SpeechPoll) -> SpeechPoll {
        while let Some(&p) = self.pending.front() {
            let before = self.endpointer.clone();
            let tick = self.endpointer.push(p, self.speaking);
            let mut next = poll;
            let mut speaking = self.speaking;
            match tick.vad {
                Some(VadEvent::Start(s)) => {
                    next.started_at = Some(SessionTime(self.origin + s));
                    speaking = true;
                }
                Some(VadEvent::End(e)) => {
                    next.ended_at = Some(SessionTime(self.origin + e));
                    speaking = false;
                }
                None => {}
            }
            if tick.endpoint.is_some() && speaking {
                // Rule 3 (or 2) cut the utterance while speech goes on: it ends here, and the
                // next one begins at the same sample.
                let at = SessionTime(self.origin + self.endpointer.current_sample());
                next.ended_at = Some(next.ended_at.unwrap_or(at));
                next.started_at = Some(at);
            }
            let clash = (poll.started_at.is_some() && next.started_at != poll.started_at)
                || (poll.ended_at.is_some() && next.ended_at != poll.ended_at);
            if clash {
                self.endpointer = before;
                break;
            }
            self.pending.pop_front();
            self.speaking = speaking;
            poll = next;
        }
        poll
    }
}

fn endpointer(config: &EndpointConfig) -> Result<Endpointer, LiveError> {
    Endpointer::new(config).map_err(|e| LiveError::Failed(format!("the live endpointer: {e}")))
}

impl<M: VadModel + Send> SpeechSource for EndpointSpeech<M> {
    fn poll(&mut self, ring: &PcmRing, _now: SessionTime) -> SpeechPoll {
        let mut poll = SpeechPoll::default();
        if !self.failed {
            let read = ring.read_from(self.next, usize::MAX);
            if let Some(lost) = &read.skipped {
                poll = self.restart_at(lost.start, read.start);
            }
            self.feed(&read.samples);
        }
        self.consume(poll)
    }
}
