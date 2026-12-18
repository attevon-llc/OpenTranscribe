//! The per-session logic of re-decode: when to decode which span of the ring, and what to say
//! about the answer. Pure and deterministic (sample times, no clocks, no threads), so every rule
//! is a unit test; [`super::redecode`] runs it on the engine's worker thread.
//!
//! One window is in flight per session at most. While the voice activity says silence nothing
//! is decoded; a new utterance's window starts `preroll_s` before the speech start (plan B2-7).
//! At a speech end one last window decodes the audio that arrived since the previous hop, then
//! the tentative tail is committed as the utterance's last words with `eou`.
//!
//! Which words a window commits is the engine's [`Policy`]: LocalAgreement-2 (two answers agree),
//! or for Whisper AlignAtt (the decoder's attention says what it has heard); both see the same
//! windows.

use std::collections::VecDeque;

use ot_engine_asr::AlignAttRequest;

use super::agreement::{AgreementConfig, LocalAgreement, Update};
use super::alignatt::{AlignAtt, AlignAttConfig};
use super::decoder::{Decoded, TimedWord};
use crate::clock::SessionTime;
use crate::protocol::{SAMPLE_RATE, ServerEvent, Word};

/// What the voice activity says about the audio up to now.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct SpeechPoll {
    /// Speech began at this sample since the previous poll.
    pub started_at: Option<SessionTime>,
    /// Speech ended at this sample since the previous poll.
    pub ended_at: Option<SessionTime>,
}

/// The re-decode loop's constants.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct RedecodeConfig {
    /// New audio between two windows of a session, ms (whisper_streaming's `min-chunk-size`).
    pub hop_ms: u32,
    /// Audio before the voice activity's speech start that the window includes, seconds.
    pub preroll_s: f64,
    /// LocalAgreement-2's constants.
    pub agreement: AgreementConfig,
    /// Which policy commits words.
    pub policy: Policy,
}

impl Default for RedecodeConfig {
    fn default() -> Self {
        Self {
            hop_ms: 1_000,
            preroll_s: 0.3,
            agreement: AgreementConfig::default(),
            policy: Policy::LocalAgreement,
        }
    }
}

/// How a re-decode engine commits words.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Policy {
    /// LocalAgreement-2 ([`super::agreement`]): what two consecutive answers agree on.
    #[default]
    LocalAgreement,
    /// AlignAtt ([`super::alignatt`]): what the decoder's attention says it has heard; Whisper
    /// only.
    AlignAtt(AlignAttConfig),
}

/// One utterance's commit state under the engine's [`Policy`].
#[derive(Debug)]
enum Commit {
    Agreement(LocalAgreement),
    AlignAtt(AlignAtt),
}

impl Commit {
    fn new(cfg: &RedecodeConfig, sep: &'static str) -> Self {
        match cfg.policy {
            Policy::LocalAgreement => Self::Agreement(LocalAgreement::new(cfg.agreement, sep)),
            Policy::AlignAtt(c) => Self::AlignAtt(AlignAtt::new(c)),
        }
    }

    fn begin(&mut self, offset_s: f64, start_sample: u64) {
        match self {
            Self::Agreement(la) => la.begin(offset_s, start_sample),
            Self::AlignAtt(aa) => aa.begin(offset_s, start_sample),
        }
    }

    fn start_sample(&self) -> u64 {
        match self {
            Self::Agreement(la) => la.start_sample(),
            Self::AlignAtt(aa) => aa.start_sample(),
        }
    }

    /// The prompt and the AlignAtt state of a window up to `end_sample`. AlignAtt may trim the
    /// buffer here: read [`Self::start_sample`] after it.
    fn prepare(&mut self, end_sample: u64, endpoint: bool) -> (String, Option<AlignAttRequest>) {
        match self {
            Self::Agreement(la) => (la.prompt(), None),
            Self::AlignAtt(aa) => (String::new(), Some(aa.request(end_sample, endpoint))),
        }
    }

    fn update(&mut self, decoded: &Decoded, end_sample: u64) -> Update {
        match self {
            Self::Agreement(la) => la.update(decoded, end_sample),
            Self::AlignAtt(aa) => aa.update(decoded, end_sample),
        }
    }

    /// Whether an ended utterance is decoded once more even with no new audio: AlignAtt holds
    /// back the words near the end of the audio until the last update
    /// (`SimulWhisperOnline.finish`); LocalAgreement-2's tail is already in hand.
    fn decodes_at_end(&self) -> bool {
        matches!(self, Self::AlignAtt(_))
    }

    /// The window up to `end_sample` had no answer.
    fn missed(&mut self, end_sample: u64) {
        if let Self::AlignAtt(aa) = self {
            aa.missed(end_sample);
        }
    }

    fn tentative(&self) -> &[TimedWord] {
        match self {
            Self::Agreement(la) => la.tentative(),
            Self::AlignAtt(_) => &[],
        }
    }

    fn finish(&mut self, end_sample: u64) -> Vec<TimedWord> {
        match self {
            Self::Agreement(la) => la.finish(end_sample),
            Self::AlignAtt(_) => Vec::new(),
        }
    }
}

/// One span of the ring to decode.
#[derive(Debug, Clone, PartialEq)]
pub(crate) struct Window {
    /// The utterance it belongs to.
    pub utt: u64,
    /// First ring sample.
    pub start_sample: u64,
    /// One past the last ring sample.
    pub end_sample: u64,
    /// Committed text before the window (empty for a decoder with no prompt).
    pub prompt: String,
    /// Whether this is the utterance's last window.
    pub endpoint: bool,
    /// Seconds of the window since the voice activity's speech start.
    pub voiced_s: f64,
    /// The AlignAtt state the window decodes with, under [`Policy::AlignAtt`].
    pub alignatt: Option<AlignAttRequest>,
}

/// What a poll or an answer produced.
#[derive(Debug, Default)]
pub(crate) struct Step {
    /// The window to decode now, if any.
    pub window: Option<Window>,
    /// Events to send, each stamped with its session time.
    pub events: Vec<(ServerEvent, SessionTime)>,
}

#[derive(Debug)]
struct Utterance {
    id: u64,
    /// The raw voice activity start, before the pre-roll.
    speech_start: u64,
    la: Commit,
    rev: u64,
    sent_words: u64,
    partial_shown: bool,
    next_start: u64,
    end_sample: Option<u64>,
}

/// One session's re-decode state.
#[derive(Debug)]
pub(crate) struct SessionCore {
    cfg: RedecodeConfig,
    sep: &'static str,
    next_utt: u64,
    current: Option<Utterance>,
    closing: VecDeque<Utterance>,
    in_flight: bool,
}

impl SessionCore {
    /// A session with no utterance yet; `sep` is the decoder's word separator.
    #[must_use]
    pub(crate) const fn new(cfg: RedecodeConfig, sep: &'static str) -> Self {
        Self {
            cfg,
            sep,
            next_utt: 0,
            current: None,
            closing: VecDeque::new(),
            in_flight: false,
        }
    }

    /// New audio is in the ring up to `now`: starts and ends utterances as `speech` says and
    /// returns the next window if one is due.
    pub(crate) fn poll(&mut self, speech: SpeechPoll, now: SessionTime) -> Step {
        match (speech.started_at, speech.ended_at) {
            // The open utterance ended, then another began.
            (Some(start), Some(end)) if end.0 <= start.0 => {
                self.end_current(end.0.min(now.0));
                self.begin(start);
            }
            (start, end) => {
                if let (Some(at), None) = (start, &self.current) {
                    self.begin(at);
                }
                if let Some(at) = end {
                    self.end_current(at.0.min(now.0));
                }
            }
        }
        self.dispatch(now)
    }

    /// Nothing is open, closing or being decoded: every `final` this session owes is out.
    #[must_use]
    pub(crate) fn is_idle(&self) -> bool {
        !self.in_flight && self.closing.is_empty() && self.current.is_none()
    }

    /// The session is stopping at `now`: the open utterance ends there.
    pub(crate) fn stop(&mut self, now: SessionTime) -> Step {
        self.end_current(now.0);
        self.dispatch(now)
    }

    /// The decoder answered `window`; `None` is a failed decode.
    pub(crate) fn apply(&mut self, window: &Window, answer: Option<&Decoded>) -> Step {
        self.in_flight = false;
        let mut events = Vec::new();
        if window.endpoint {
            if let Some(mut u) = self.closing.pop_front() {
                let mut words =
                    answer.map_or_else(Vec::new, |d| u.la.update(d, window.end_sample).committed);
                words.extend(u.la.finish(window.end_sample));
                Self::final_event(&mut u, words, true, &mut events);
            }
        } else {
            let is_current = self.current.as_ref().is_some_and(|u| u.id == window.utt);
            let found = self
                .current
                .iter_mut()
                .chain(self.closing.iter_mut())
                .find(|u| u.id == window.utt);
            match (found, answer) {
                (Some(u), Some(d)) => {
                    let committed = u.la.update(d, window.end_sample).committed;
                    Self::final_event(u, committed, false, &mut events);
                    if is_current {
                        Self::partial_event(u, window.end_sample, &mut events);
                    }
                }
                (Some(u), None) => u.la.missed(window.end_sample),
                (None, _) => {}
            }
        }
        let mut step = self.dispatch(SessionTime(window.end_sample));
        events.append(&mut step.events);
        Step {
            window: step.window,
            events,
        }
    }

    fn begin(&mut self, at: SessionTime) {
        let preroll = SessionTime::from_seconds(self.cfg.preroll_s).0;
        let start = at.0.saturating_sub(preroll);
        let mut la = Commit::new(&self.cfg, self.sep);
        la.begin(SessionTime(start).seconds(), start);
        self.next_utt += 1;
        self.current = Some(Utterance {
            id: self.next_utt,
            speech_start: at.0,
            la,
            rev: 0,
            sent_words: 0,
            partial_shown: false,
            next_start: start,
            end_sample: None,
        });
    }

    fn end_current(&mut self, end_sample: u64) {
        if let Some(mut u) = self.current.take() {
            u.end_sample = Some(end_sample);
            self.closing.push_back(u);
        }
    }

    fn dispatch(&mut self, now: SessionTime) -> Step {
        let mut step = Step::default();
        if self.in_flight {
            return step;
        }
        // An ended utterance with no new audio since its last window needs no decode under
        // LocalAgreement-2: its tail is the answer already in hand.
        while let Some(front) = self.closing.front_mut() {
            let end = front.end_sample.unwrap_or(front.next_start);
            let last_decode = front.la.decodes_at_end() && end > front.la.start_sample();
            if end > front.next_start || last_decode {
                self.in_flight = true;
                let (prompt, alignatt) = front.la.prepare(end, true);
                let start = front.la.start_sample();
                step.window = Some(Window {
                    utt: front.id,
                    start_sample: start,
                    end_sample: end,
                    prompt,
                    endpoint: true,
                    voiced_s: voiced_s(front.speech_start, start, end),
                    alignatt,
                });
                return step;
            }
            let Some(mut u) = self.closing.pop_front() else {
                break;
            };
            let words = u.la.finish(end);
            Self::final_event(&mut u, words, true, &mut step.events);
        }
        let hop = u64::from(self.cfg.hop_ms) * u64::from(SAMPLE_RATE) / 1_000;
        if let Some(u) = self
            .current
            .as_mut()
            .filter(|u| now.0 >= u.next_start + hop)
        {
            u.next_start = now.0;
            self.in_flight = true;
            let (prompt, alignatt) = u.la.prepare(now.0, false);
            let start = u.la.start_sample();
            step.window = Some(Window {
                utt: u.id,
                start_sample: start,
                end_sample: now.0,
                prompt,
                endpoint: false,
                voiced_s: voiced_s(u.speech_start, start, now.0),
                alignatt,
            });
        }
        step
    }

    fn final_event(
        u: &mut Utterance,
        words: Vec<TimedWord>,
        eou: bool,
        events: &mut Vec<(ServerEvent, SessionTime)>,
    ) {
        if words.is_empty() && !(eou && u.sent_words > 0) {
            return;
        }
        let at = words
            .last()
            .map_or(SessionTime::default(), |w| SessionTime::from_seconds(w.end));
        let n = words.len() as u64;
        events.push((
            ServerEvent::Final {
                utt: u.id,
                idx: u.sent_words,
                words: words.iter().map(wire).collect(),
                speaker: None,
                eou,
            },
            at,
        ));
        u.sent_words += n;
    }

    fn partial_event(
        u: &mut Utterance,
        end_sample: u64,
        events: &mut Vec<(ServerEvent, SessionTime)>,
    ) {
        let tail = u.la.tentative();
        if tail.is_empty() && !u.partial_shown {
            return;
        }
        u.rev += 1;
        u.partial_shown = !tail.is_empty();
        events.push((
            ServerEvent::Partial {
                utt: u.id,
                rev: u.rev,
                text: tail
                    .iter()
                    .map(|w| w.text.trim())
                    .collect::<Vec<_>>()
                    .join(" "),
                words: tail.iter().map(wire).collect(),
            },
            SessionTime(end_sample),
        ));
    }
}

/// Seconds of the window `start..end` at or after the speech start.
fn voiced_s(speech_start: u64, start: u64, end: u64) -> f64 {
    SessionTime(end.saturating_sub(speech_start.max(start))).seconds()
}

fn wire(w: &TimedWord) -> Word {
    Word {
        w: w.text.trim().to_owned(),
        start: w.start,
        end: w.end,
        conf: w.conf,
        speaker: None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const S: u64 = SAMPLE_RATE as u64;

    fn core() -> SessionCore {
        SessionCore::new(RedecodeConfig::default(), " ")
    }

    fn hyp(words: &[(&str, f64, f64)], ends: &[f64]) -> Decoded {
        Decoded {
            words: words
                .iter()
                .map(|(t, a, b)| TimedWord {
                    start: *a,
                    end: *b,
                    text: (*t).to_owned(),
                    conf: 1.0,
                })
                .collect(),
            segment_ends: ends.to_vec(),
            alignatt: None,
        }
    }

    fn started(at: u64) -> SpeechPoll {
        SpeechPoll {
            started_at: Some(SessionTime(at)),
            ended_at: None,
        }
    }

    fn texts(events: &[(ServerEvent, SessionTime)]) -> Vec<String> {
        events
            .iter()
            .map(|(e, _)| match e {
                ServerEvent::Partial { text, .. } => format!("partial:{text}"),
                ServerEvent::Final { words, eou, .. } => format!(
                    "final:{}{}",
                    words
                        .iter()
                        .map(|w| w.w.as_str())
                        .collect::<Vec<_>>()
                        .join(" "),
                    if *eou { ":eou" } else { "" }
                ),
                _ => "other".to_owned(),
            })
            .collect()
    }

    #[test]
    fn a_window_says_how_much_of_it_is_speech_not_pre_roll() {
        let mut c = core();
        let start = 2 * S;
        let w = c
            .poll(started(start), SessionTime(start + S))
            .window
            .expect("due");
        assert_eq!(w.start_sample, start - 4_800, "0.3 s of pre-roll");
        assert!((w.voiced_s - 1.0).abs() < 1e-9, "{}", w.voiced_s);
        // A speech start at the very beginning has no pre-roll to take off.
        let mut c = core();
        let w = c.poll(started(0), SessionTime(S)).window.expect("due");
        assert!((w.voiced_s - 1.0).abs() < 1e-9, "{}", w.voiced_s);
    }

    #[test]
    fn nothing_is_decoded_while_the_voice_activity_says_silence() {
        let mut c = core();
        for sec in 1..=30 {
            let step = c.poll(SpeechPoll::default(), SessionTime(sec * S));
            assert!(
                step.window.is_none() && step.events.is_empty(),
                "second {sec}"
            );
        }
    }

    #[test]
    fn a_window_starts_the_preroll_before_the_speech_and_follows_the_hop() {
        let mut c = core();
        let start = 2 * S;
        let step = c.poll(started(start), SessionTime(start + 8_000));
        assert!(step.window.is_none(), "half a hop of speech is not due");
        let now = SessionTime(start + 16_000);
        let w = c.poll(SpeechPoll::default(), now).window.expect("due");
        assert_eq!(w.start_sample, start - 4_800, "0.3 s of pre-roll");
        assert_eq!(w.end_sample, now.0);
        assert!(!w.endpoint && w.prompt.is_empty());
        // One window at a time: nothing more until it is answered.
        let later = SessionTime(start + 48_000);
        assert!(c.poll(SpeechPoll::default(), later).window.is_none());
    }

    #[test]
    fn two_agreeing_answers_commit_and_the_tail_stays_a_partial() {
        let mut c = core();
        let first = c
            .poll(started(0), SessionTime(S))
            .window
            .expect("first window");
        let a = hyp(&[("hello", 0.0, 0.4), ("there", 0.4, 0.9)], &[0.9]);
        let step = c.apply(&first, Some(&a));
        assert_eq!(texts(&step.events), ["partial:hello there"]);
        let second = c
            .poll(SpeechPoll::default(), SessionTime(2 * S))
            .window
            .expect("second window");
        let b = hyp(
            &[
                ("hello", 0.0, 0.4),
                ("there", 0.4, 0.9),
                ("friend", 0.9, 1.4),
            ],
            &[1.4],
        );
        let step = c.apply(&second, Some(&b));
        assert_eq!(texts(&step.events), ["final:hello there", "partial:friend"]);
        match &step.events[0].0 {
            ServerEvent::Final { utt, idx, .. } => assert_eq!((*utt, *idx), (1, 0)),
            other => panic!("{other:?}"),
        }
    }

    #[test]
    fn a_speech_end_decodes_the_last_audio_then_commits_the_tail_with_eou() {
        let mut c = core();
        let w1 = c.poll(started(0), SessionTime(S)).window.expect("window");
        c.apply(&w1, Some(&hyp(&[("one", 0.0, 0.5)], &[0.5])));
        let end = SpeechPoll {
            started_at: None,
            ended_at: Some(SessionTime(S + 8_000)),
        };
        let w2 = c
            .poll(end, SessionTime(S + 12_000))
            .window
            .expect("endpoint window");
        assert!(w2.endpoint);
        assert_eq!(w2.end_sample, S + 8_000, "up to the speech end, not to now");
        let step = c.apply(
            &w2,
            Some(&hyp(&[("one", 0.0, 0.5), ("two", 0.5, 0.9)], &[0.9])),
        );
        assert_eq!(texts(&step.events), ["final:one two:eou"]);
    }

    #[test]
    fn a_speech_end_with_no_new_audio_commits_without_decoding() {
        let mut c = core();
        let w1 = c.poll(started(0), SessionTime(S)).window.expect("window");
        c.apply(&w1, Some(&hyp(&[("one", 0.0, 0.5)], &[0.5])));
        let end = SpeechPoll {
            started_at: None,
            ended_at: Some(SessionTime(S)),
        };
        let step = c.poll(end, SessionTime(S + 4_000));
        assert!(step.window.is_none());
        assert_eq!(texts(&step.events), ["final:one:eou"]);
    }

    #[test]
    fn a_failed_endpoint_decode_still_commits_what_was_heard() {
        let mut c = core();
        let w1 = c.poll(started(0), SessionTime(S)).window.expect("window");
        c.apply(&w1, Some(&hyp(&[("one", 0.0, 0.5)], &[0.5])));
        let end = SpeechPoll {
            started_at: None,
            ended_at: Some(SessionTime(2 * S)),
        };
        let w2 = c
            .poll(end, SessionTime(2 * S))
            .window
            .expect("endpoint window");
        let step = c.apply(&w2, None);
        assert_eq!(texts(&step.events), ["final:one:eou"]);
    }

    #[test]
    fn a_second_utterance_waits_for_the_first_ones_last_window() {
        let mut c = core();
        let w1 = c.poll(started(0), SessionTime(S)).window.expect("window");
        c.apply(&w1, Some(&hyp(&[("one", 0.0, 0.5)], &[0.5])));
        let end = SpeechPoll {
            started_at: Some(SessionTime(3 * S)),
            ended_at: Some(SessionTime(2 * S)),
        };
        let first_end = c.poll(end, SessionTime(3 * S)).window.expect("endpoint");
        assert!(first_end.endpoint && first_end.utt == 1);
        let step = c.apply(&first_end, Some(&hyp(&[("one", 0.0, 0.5)], &[0.5])));
        assert_eq!(texts(&step.events), ["final:one:eou"]);
        let second = c.poll(SpeechPoll::default(), SessionTime(4 * S + 1)).window;
        assert_eq!(second.map(|w| w.utt), Some(2));
    }

    #[test]
    fn an_utterance_cut_while_speech_goes_on_ends_and_the_next_one_begins_there() {
        let mut c = core();
        let w1 = c.poll(started(0), SessionTime(S)).window.expect("window");
        c.apply(&w1, Some(&hyp(&[("one", 0.0, 0.5)], &[0.5])));
        // Rule 3 of the endpointer: the end and the new start are the same sample.
        let cut = SpeechPoll {
            started_at: Some(SessionTime(2 * S)),
            ended_at: Some(SessionTime(2 * S)),
        };
        let last = c.poll(cut, SessionTime(2 * S)).window.expect("endpoint");
        assert!(last.endpoint && last.utt == 1);
        let step = c.apply(&last, Some(&hyp(&[("one", 0.0, 0.5)], &[0.5])));
        assert_eq!(texts(&step.events), ["final:one:eou"]);
        let next = c.poll(SpeechPoll::default(), SessionTime(3 * S + 1)).window;
        assert_eq!(next.map(|w| w.utt), Some(2), "the new utterance was begun");
    }

    fn aligned() -> SessionCore {
        let cfg = RedecodeConfig {
            policy: Policy::AlignAtt(AlignAttConfig::default()),
            ..RedecodeConfig::default()
        };
        SessionCore::new(cfg, "")
    }

    fn kept(tokens: &[u32], words: &[(&str, f64, f64)]) -> Decoded {
        Decoded {
            alignatt: Some(ot_engine_asr::AlignAttOutcome {
                tokens: tokens.to_vec(),
                last_attend_frame: 30,
                context: String::new(),
            }),
            ..hyp(words, &[])
        }
    }

    #[test]
    fn alignatt_commits_each_answer_at_once_and_forces_it_in_the_next_window() {
        let mut c = aligned();
        let w1 = c.poll(started(0), SessionTime(S)).window.expect("window");
        let state = w1.alignatt.as_ref().expect("AlignAtt state");
        assert!(state.forced.is_empty() && !state.is_last);
        assert!(w1.prompt.is_empty(), "no text prompt");
        let step = c.apply(&w1, Some(&kept(&[7, 8], &[(" one", 0.0, 0.4)])));
        assert_eq!(
            texts(&step.events),
            ["final:one"],
            "no partial, no second answer"
        );
        let w2 = c
            .poll(SpeechPoll::default(), SessionTime(2 * S))
            .window
            .expect("window");
        let state = w2.alignatt.as_ref().expect("AlignAtt state");
        assert_eq!(state.forced, [7, 8]);
        assert_eq!(state.last_attend_frame, 30);
        assert_eq!(
            w2.start_sample, w1.start_sample,
            "the buffer is not trimmed"
        );
    }

    #[test]
    fn an_alignatt_utterance_is_decoded_once_more_at_its_end_even_with_no_new_audio() {
        let mut c = aligned();
        let w1 = c.poll(started(0), SessionTime(S)).window.expect("window");
        c.apply(&w1, Some(&kept(&[7], &[(" one", 0.0, 0.4)])));
        let end = SpeechPoll {
            started_at: None,
            ended_at: Some(SessionTime(S)),
        };
        let last = c
            .poll(end, SessionTime(S + 4_000))
            .window
            .expect("last window");
        assert!(last.endpoint);
        let state = last.alignatt.as_ref().expect("AlignAtt state");
        assert!(
            state.is_last,
            "the held-back tail is decoded with the last threshold"
        );
        assert_eq!(state.forced, [7]);
        let step = c.apply(&last, Some(&kept(&[9], &[(" two", 0.6, 0.9)])));
        assert_eq!(texts(&step.events), ["final:two:eou"]);
        assert!(c.is_idle());
    }

    #[test]
    fn a_failed_alignatt_window_leaves_the_forced_tokens_as_they_were() {
        let mut c = aligned();
        let w1 = c.poll(started(0), SessionTime(S)).window.expect("window");
        c.apply(&w1, Some(&kept(&[7], &[(" one", 0.0, 0.4)])));
        let w2 = c
            .poll(SpeechPoll::default(), SessionTime(2 * S))
            .window
            .expect("window");
        assert!(c.apply(&w2, None).events.is_empty());
        let w3 = c
            .poll(SpeechPoll::default(), SessionTime(3 * S))
            .window
            .expect("window");
        assert_eq!(w3.alignatt.as_ref().expect("state").forced, [7]);
    }
}
