//! The final segments of a session, as the batch hand-off reads them: `Checkpoint` segments
//! while the session runs, the `SessionEnded` tail at its end.
//!
//! `final` events append committed words to an utterance; this log folds them back into one
//! segment per utterance and follows `speaker_relabel`, the only way a speaker number changes
//! (protocol §3.4), so the segments carry the numbers the client ended with.
//!
//! **What a checkpoint carries:** only finished utterances (their last `final` had `eou`), in
//! utterance order, and only the run that follows the last one sent: it stops at the first
//! utterance still open, so the API's checkpoints stay in time order.
//!
//! **The relabel rule:** an utterance already sent can still change, by a `speaker_relabel` (the
//! diarizer merged or split a speaker) or a late `final`; and a checkpoint the API never
//! acknowledged may or may not be stored. Either way the tail at the end re-sends **every
//! segment from the first such utterance on**, and the API replaces its stored segments from
//! that segment's start (`services/live/draft.merge_tail`). With nothing changed the tail is
//! the utterances no acknowledged checkpoint carried.

use std::collections::BTreeMap;

use crate::protocol::{ServerEvent, Word};

/// One utterance: its words and the generic speaker number, when known.
#[derive(Debug, Clone, PartialEq)]
pub struct FinalSegment {
    /// The words joined by single spaces.
    pub text: String,
    /// Start of the first word, session seconds.
    pub start: f64,
    /// End of the last word, session seconds.
    pub end: f64,
    /// Generic speaker number.
    pub speaker: Option<u32>,
    /// The words.
    pub words: Vec<Word>,
}

/// Where an utterance is on its way to the API.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
enum Sent {
    /// In no checkpoint yet.
    #[default]
    No,
    /// In the checkpoint being sent.
    InFlight,
    /// In a checkpoint the API stored.
    Acked,
}

#[derive(Debug, Default)]
struct Utterance {
    words: Vec<Word>,
    speaker: Option<u32>,
    eou: bool,
    sent: Sent,
}

impl Utterance {
    fn segment(&self) -> Option<FinalSegment> {
        let first = self.words.first()?;
        let last = self.words.last()?;
        Some(FinalSegment {
            text: self
                .words
                .iter()
                .map(|w| w.w.trim())
                .collect::<Vec<_>>()
                .join(" "),
            start: first.start,
            end: last.end,
            speaker: self.speaker,
            words: self.words.clone(),
        })
    }
}

/// Folds `final` and `speaker_relabel` events into segments, and tracks which a checkpoint
/// carried.
#[derive(Debug, Default)]
pub struct SegmentLog {
    utterances: BTreeMap<u64, Utterance>,
    /// The first sent utterance that changed afterwards.
    resend_from: Option<u64>,
}

impl SegmentLog {
    /// Takes note of `event`; anything but `final` and `speaker_relabel` is ignored.
    pub fn record(&mut self, event: &ServerEvent) {
        match event {
            ServerEvent::Final {
                utt,
                idx,
                words,
                speaker,
                eou,
            } => {
                let u = self.utterances.entry(*utt).or_default();
                let changed_after_sent = u.sent != Sent::No;
                u.words
                    .truncate(usize::try_from(*idx).unwrap_or(usize::MAX));
                u.words.extend(words.iter().cloned());
                if speaker.is_some() {
                    u.speaker = *speaker;
                }
                u.eou = *eou;
                if changed_after_sent {
                    self.resend_from(*utt);
                }
            }
            ServerEvent::SpeakerRelabel { from, to, .. } => {
                let mut first_sent = None;
                for (&utt, u) in &mut self.utterances {
                    if u.speaker == Some(*from) {
                        u.speaker = Some(*to);
                        if u.sent != Sent::No && first_sent.is_none() {
                            first_sent = Some(utt);
                        }
                    }
                }
                if let Some(utt) = first_sent {
                    self.resend_from(utt);
                }
            }
            _ => {}
        }
    }

    fn resend_from(&mut self, utt: u64) {
        self.resend_from = Some(self.resend_from.map_or(utt, |r| r.min(utt)));
    }

    /// The finished utterances after the last one sent, up to the first still open; they are in
    /// flight from now on. An utterance with no words is passed over (it has no segment).
    pub fn take_checkpoint(&mut self) -> Vec<FinalSegment> {
        let mut out = Vec::new();
        for u in self.utterances.values_mut().filter(|u| u.sent == Sent::No) {
            if !u.eou {
                break;
            }
            u.sent = Sent::InFlight;
            out.extend(u.segment());
        }
        out
    }

    /// The API stored the checkpoint in flight.
    pub fn ack_checkpoint(&mut self) {
        for u in self.utterances.values_mut() {
            if u.sent == Sent::InFlight {
                u.sent = Sent::Acked;
            }
        }
    }

    /// What `SessionEnded` carries: every segment from the first utterance that no stored
    /// checkpoint carried, or from the first sent one that changed, whichever comes first.
    #[must_use]
    pub fn tail(&self) -> Vec<FinalSegment> {
        let unstored = self
            .utterances
            .iter()
            .find(|(_, u)| u.sent != Sent::Acked)
            .map(|(&utt, _)| utt);
        let from = match (unstored, self.resend_from) {
            (Some(a), Some(b)) => a.min(b),
            (a, b) => a.or(b).unwrap_or(u64::MAX),
        };
        self.utterances
            .range(from..)
            .filter_map(|(_, u)| u.segment())
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::protocol::RelabelReason;

    fn word(w: &str, start: f64, end: f64) -> Word {
        Word {
            w: w.to_owned(),
            start,
            end,
            conf: 0.9,
        }
    }

    fn fin(utt: u64, idx: u64, words: Vec<Word>, speaker: Option<u32>) -> ServerEvent {
        ServerEvent::Final {
            utt,
            idx,
            words,
            speaker,
            eou: false,
        }
    }

    /// The last `final` of utterance `utt`: one word, end of utterance.
    fn done(utt: u64, text: &str, start: f64, speaker: u32) -> ServerEvent {
        ServerEvent::Final {
            utt,
            idx: 0,
            words: vec![word(text, start, start + 0.5)],
            speaker: Some(speaker),
            eou: true,
        }
    }

    fn texts(segments: &[FinalSegment]) -> Vec<(&str, Option<u32>)> {
        segments
            .iter()
            .map(|s| (s.text.as_str(), s.speaker))
            .collect()
    }

    fn relabel(from: u32, to: u32) -> ServerEvent {
        ServerEvent::SpeakerRelabel {
            from,
            to,
            reason: RelabelReason::Merge,
        }
    }

    #[test]
    fn a_checkpoint_carries_finished_utterances_up_to_the_first_open_one() {
        let mut log = SegmentLog::default();
        log.record(&done(0, "a", 0.0, 1));
        log.record(&fin(1, 0, vec![word("b", 1.0, 1.2)], Some(2)));
        log.record(&done(2, "c", 2.0, 1));
        assert_eq!(texts(&log.take_checkpoint()), [("a", Some(1))]);
        assert!(log.take_checkpoint().is_empty(), "nothing new is finished");
        log.record(&done(1, "b", 1.0, 2));
        log.ack_checkpoint();
        assert_eq!(
            texts(&log.take_checkpoint()),
            [("b", Some(2)), ("c", Some(1))]
        );
    }

    #[test]
    fn with_no_change_the_tail_is_what_no_acknowledged_checkpoint_carried() {
        let mut log = SegmentLog::default();
        log.record(&done(0, "a", 0.0, 1));
        log.take_checkpoint();
        log.ack_checkpoint();
        log.record(&done(1, "b", 1.0, 2));
        log.record(&fin(2, 0, vec![word("c", 2.0, 2.2)], Some(1)));
        assert_eq!(texts(&log.tail()), [("b", Some(2)), ("c", Some(1))]);
    }

    #[test]
    fn a_relabel_of_a_sent_utterance_resends_the_whole_tail_from_it() {
        let mut log = SegmentLog::default();
        log.record(&done(0, "a", 0.0, 1));
        log.record(&done(1, "b", 1.0, 2));
        log.record(&done(2, "c", 2.0, 1));
        log.take_checkpoint();
        log.ack_checkpoint();
        log.record(&done(3, "d", 3.0, 2));
        log.record(&relabel(2, 1));
        assert_eq!(
            texts(&log.tail()),
            [("b", Some(1)), ("c", Some(1)), ("d", Some(1))]
        );
    }

    #[test]
    fn a_relabel_of_unsent_utterances_only_changes_their_numbers() {
        let mut log = SegmentLog::default();
        log.record(&done(0, "a", 0.0, 1));
        log.take_checkpoint();
        log.ack_checkpoint();
        log.record(&done(1, "b", 1.0, 2));
        log.record(&relabel(2, 1));
        assert_eq!(texts(&log.tail()), [("b", Some(1))]);
    }

    #[test]
    fn an_unacknowledged_checkpoint_is_in_the_tail_again() {
        let mut log = SegmentLog::default();
        log.record(&done(0, "a", 0.0, 1));
        log.take_checkpoint();
        log.ack_checkpoint();
        log.record(&done(1, "b", 1.0, 2));
        log.take_checkpoint();
        log.record(&done(2, "c", 2.0, 2));
        assert_eq!(texts(&log.tail()), [("b", Some(2)), ("c", Some(2))]);
    }

    #[test]
    fn finals_of_one_utterance_become_one_segment() {
        let mut log = SegmentLog::default();
        log.record(&fin(0, 0, vec![word(" hello", 0.0, 0.4)], Some(0)));
        log.record(&fin(0, 1, vec![word(" there", 0.4, 0.9)], None));
        log.record(&fin(1, 0, vec![word("hi", 1.0, 1.2)], Some(1)));
        let s = log.tail();
        assert_eq!(s.len(), 2);
        assert_eq!(s[0].text, "hello there");
        assert_eq!((s[0].start, s[0].end, s[0].speaker), (0.0, 0.9, Some(0)));
        assert_eq!(s[1].speaker, Some(1));
    }

    #[test]
    fn a_relabel_moves_the_segments_of_the_old_number() {
        let mut log = SegmentLog::default();
        log.record(&fin(0, 0, vec![word("a", 0.0, 0.1)], Some(4)));
        log.record(&fin(1, 0, vec![word("b", 0.2, 0.3)], Some(2)));
        log.record(&ServerEvent::SpeakerRelabel {
            from: 4,
            to: 2,
            reason: RelabelReason::Merge,
        });
        assert_eq!(
            log.tail().iter().map(|s| s.speaker).collect::<Vec<_>>(),
            [Some(2), Some(2)]
        );
    }
}
