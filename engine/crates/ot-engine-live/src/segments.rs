//! The final segments of a session, as the batch hand-off reads them: `Checkpoint` segments
//! while the session runs, the `SessionEnded` tail at its end.
//!
//! `final` events append committed words to an utterance; `turn` events say who spoke when. The
//! log folds an utterance's words back together and gives each word its speaker by overlap with
//! the turns, through the batch assembly (`word_speakers`): an utterance becomes one segment per
//! run of words by one speaker. It follows `speaker_relabel`, the only way a speaker number
//! changes (protocol §3.4), so the segments carry the numbers the client ended with.
//!
//! **What a checkpoint carries:** only finished utterances (their last `final` had `eou`) whose
//! time the diarizer has settled (or that waited `LABEL_WAIT_MAX_S` for it), in utterance
//! order, and only the run that follows the last one sent: it stops at the first utterance not
//! ready, so the API's checkpoints stay in time order.
//!
//! **The relabel rule:** an utterance already sent can still change, by a `speaker_relabel` (the
//! diarizer merged or split a speaker), a late `final`, or turns that reached it after it was
//! sent; and a checkpoint the API never acknowledged may or may not be stored. Either way the
//! tail at the end re-sends **every segment from the first such utterance on**, and the API
//! replaces its stored segments from that segment's start (`services/live/draft.merge_tail`).
//! An utterance "changed" when its segments today differ from what its checkpoint carried. With
//! nothing changed the tail is the utterances no acknowledged checkpoint carried.

use std::collections::BTreeMap;

use crate::protocol::{ServerEvent, Word};
use crate::word_speakers::Diarization;

/// How long a finished utterance waits for the diarizer to settle its time before a checkpoint
/// carries it anyway, session seconds. The diarizer runs about 1.5 s behind the audio; a longer
/// lag means it is failing, and the tail corrects the speakers once its turns arrive.
pub(crate) const LABEL_WAIT_MAX_S: f64 = 5.0;

/// One segment of an utterance: its words and the generic speaker number, when known.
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
    /// The words, each with its speaker.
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
    /// The speaker its `final`s named, used when there are no turns.
    speaker: Option<u32>,
    eou: bool,
    sent: Sent,
    /// The segments the last checkpoint that carried it sent.
    carried: Vec<FinalSegment>,
}

/// Folds `final`, `turn` and `speaker_relabel` events into segments, and tracks which a
/// checkpoint carried.
#[derive(Debug, Default)]
pub(crate) struct SegmentLog {
    utterances: BTreeMap<u64, Utterance>,
    diar: Diarization,
}

impl SegmentLog {
    /// Gives the settled words of a `final` their speakers (`Diarization::label_final`), and
    /// the `final` its own when every word has one. Anything else is left as it is.
    pub(crate) fn label(&self, event: &mut ServerEvent) {
        if let ServerEvent::Final { words, speaker, .. } = event
            && let Some(s) = self.diar.label_final(words)
        {
            *speaker = Some(s);
        }
    }

    /// Takes note of `event`; anything but `final`, `turn` and `speaker_relabel` is ignored.
    pub(crate) fn record(&mut self, event: &ServerEvent) {
        match event {
            ServerEvent::Final {
                utt,
                idx,
                words,
                speaker,
                eou,
            } => {
                let u = self.utterances.entry(*utt).or_default();
                u.words
                    .truncate(usize::try_from(*idx).unwrap_or(usize::MAX));
                u.words.extend(words.iter().cloned());
                if speaker.is_some() {
                    u.speaker = *speaker;
                }
                u.eou = *eou;
            }
            ServerEvent::Turn {
                start,
                end,
                speaker,
                ..
            } => self.diar.turn(*start, *end, *speaker),
            ServerEvent::SpeakerRelabel { from, to, .. } => {
                self.diar.relabel(*from, *to);
                for u in self.utterances.values_mut() {
                    if u.speaker == Some(*from) {
                        u.speaker = Some(*to);
                    }
                }
            }
            _ => {}
        }
    }

    /// The diarizer has run up to session second `t`; `f64::INFINITY` once it has finished.
    pub(crate) fn diarized_to(&mut self, t: f64) {
        self.diar.diarized_to(t);
    }

    fn segments(&self, u: &Utterance) -> Vec<FinalSegment> {
        self.diar.segments(&u.words, u.speaker)
    }

    /// The finished utterances after the last one sent, up to the first still open or whose
    /// speakers the diarizer has not settled yet (for at most [`LABEL_WAIT_MAX_S`] past `now`,
    /// session seconds); they are in flight from now on. An utterance with no words is passed
    /// over (it has no segment).
    pub(crate) fn take_checkpoint(&mut self, now: f64) -> Vec<FinalSegment> {
        let mut out = Vec::new();
        let ready: Vec<u64> = self
            .utterances
            .iter()
            .filter(|(_, u)| u.sent == Sent::No)
            .take_while(|(_, u)| {
                let end = u.words.last().map_or(0.0, |w| w.end);
                u.eou && (self.diar.settled(end) || end + LABEL_WAIT_MAX_S <= now)
            })
            .map(|(&utt, _)| utt)
            .collect();
        for utt in ready {
            let Some(u) = self.utterances.get(&utt) else {
                continue;
            };
            let segments = self.segments(u);
            out.extend(segments.iter().cloned());
            if let Some(u) = self.utterances.get_mut(&utt) {
                u.sent = Sent::InFlight;
                u.carried = segments;
            }
        }
        out
    }

    /// The API stored the checkpoint in flight.
    pub(crate) fn ack_checkpoint(&mut self) {
        for u in self.utterances.values_mut() {
            if u.sent == Sent::InFlight {
                u.sent = Sent::Acked;
            }
        }
    }

    /// What `SessionEnded` carries: every segment from the first utterance that no stored
    /// checkpoint carried, or from the first sent one whose segments changed since (a relabel,
    /// a late `final`, turns that arrived after it was sent), whichever comes first.
    #[must_use]
    pub(crate) fn tail(&self) -> Vec<FinalSegment> {
        let from = self
            .utterances
            .iter()
            .find(|(_, u)| u.sent != Sent::Acked || self.segments(u) != u.carried)
            .map_or(u64::MAX, |(&utt, _)| utt);
        self.utterances
            .range(from..)
            .flat_map(|(_, u)| self.segments(u))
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
            speaker: None,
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
        assert_eq!(texts(&log.take_checkpoint(0.0)), [("a", Some(1))]);
        assert!(
            log.take_checkpoint(0.0).is_empty(),
            "nothing new is finished"
        );
        log.record(&done(1, "b", 1.0, 2));
        log.ack_checkpoint();
        assert_eq!(
            texts(&log.take_checkpoint(0.0)),
            [("b", Some(2)), ("c", Some(1))]
        );
    }

    #[test]
    fn with_no_change_the_tail_is_what_no_acknowledged_checkpoint_carried() {
        let mut log = SegmentLog::default();
        log.record(&done(0, "a", 0.0, 1));
        log.take_checkpoint(0.0);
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
        log.take_checkpoint(0.0);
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
        log.take_checkpoint(0.0);
        log.ack_checkpoint();
        log.record(&done(1, "b", 1.0, 2));
        log.record(&relabel(2, 1));
        assert_eq!(texts(&log.tail()), [("b", Some(1))]);
    }

    #[test]
    fn an_unacknowledged_checkpoint_is_in_the_tail_again() {
        let mut log = SegmentLog::default();
        log.record(&done(0, "a", 0.0, 1));
        log.take_checkpoint(0.0);
        log.ack_checkpoint();
        log.record(&done(1, "b", 1.0, 2));
        log.take_checkpoint(0.0);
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

    fn turn(start: f64, end: f64, speaker: u32) -> ServerEvent {
        ServerEvent::Turn {
            start,
            end,
            speaker,
            provisional: false,
        }
    }

    /// One utterance spoken by two speakers: speaker 1 to 1.0 s, speaker 2 after.
    fn two_voices(log: &mut SegmentLog) {
        log.diarized_to(0.0);
        log.record(&ServerEvent::Final {
            utt: 0,
            idx: 0,
            words: vec![
                word("hello", 0.2, 0.6),
                word("there", 0.6, 0.9),
                word("hi", 1.2, 1.5),
            ],
            speaker: None,
            eou: true,
        });
        log.record(&turn(0.0, 1.0, 1));
        log.record(&turn(1.0, 2.0, 2));
    }

    #[test]
    fn a_checkpoint_waits_for_the_diarizer_then_splits_by_speaker() {
        let mut log = SegmentLog::default();
        two_voices(&mut log);
        assert!(
            log.take_checkpoint(1.6).is_empty(),
            "the diarizer has not reached 1.5 s"
        );
        log.diarized_to(2.0);
        let c = log.take_checkpoint(2.5);
        assert_eq!(texts(&c), [("hello there", Some(1)), ("hi", Some(2))]);
        assert_eq!(
            c.iter()
                .flat_map(|s| s.words.iter().map(|w| w.speaker))
                .collect::<Vec<_>>(),
            [Some(1), Some(1), Some(2)]
        );
    }

    #[test]
    fn a_stalled_diarizer_holds_a_checkpoint_only_so_long() {
        let mut log = SegmentLog::default();
        two_voices(&mut log);
        assert!(log.take_checkpoint(1.5 + LABEL_WAIT_MAX_S - 0.1).is_empty());
        assert_eq!(log.take_checkpoint(1.5 + LABEL_WAIT_MAX_S).len(), 2);
    }

    #[test]
    fn turns_that_reach_a_sent_utterance_late_resend_it() {
        let mut log = SegmentLog::default();
        log.diarized_to(0.0);
        log.record(&done(0, "a", 0.0, 1));
        log.record(&turn(0.0, 0.2, 1));
        log.take_checkpoint(10.0);
        log.ack_checkpoint();
        assert!(log.tail().is_empty(), "nothing changed");
        log.record(&turn(0.2, 0.6, 2));
        log.diarized_to(f64::INFINITY);
        assert_eq!(texts(&log.tail()), [("a", Some(2))]);
    }

    #[test]
    fn a_relabel_renames_the_turns_the_words_follow() {
        let mut log = SegmentLog::default();
        two_voices(&mut log);
        log.diarized_to(2.0);
        log.take_checkpoint(2.0);
        log.ack_checkpoint();
        log.record(&relabel(2, 1));
        assert_eq!(texts(&log.tail()), [("hello there hi", Some(1))]);
    }

    #[test]
    fn a_settled_final_is_labelled_on_its_way_out() {
        let mut log = SegmentLog::default();
        log.record(&turn(0.0, 1.0, 1));
        log.record(&turn(1.0, 2.0, 2));
        log.diarized_to(1.4);
        let mut e = fin(
            0,
            0,
            vec![
                word("a", 0.2, 0.6),
                word("b", 1.0, 1.3),
                word("c", 1.3, 1.6),
            ],
            None,
        );
        log.label(&mut e);
        let ServerEvent::Final { words, speaker, .. } = &e else {
            unreachable!("a final stays a final")
        };
        assert_eq!(
            words.iter().map(|w| w.speaker).collect::<Vec<_>>(),
            [Some(1), Some(2), None]
        );
        assert_eq!(*speaker, None, "one word is not settled yet");
    }
}
