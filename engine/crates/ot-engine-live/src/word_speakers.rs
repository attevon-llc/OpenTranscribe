//! Which speaker said each word: the session's diarization turns, and the batch assembly's rule
//! applied to them (`ot_engine_assemble::assign_speakers` at word granularity, then
//! `resegment_by_speaker`). There is no live rule of its own (Wave 4 plan section 9.3: "words
//! get their speaker by time overlap through `ot-engine-assemble`").
//!
//! **Settled time.** diart's ticks tile the time axis and a tick's output for its region never
//! changes afterwards; a turn that reaches the region's end is *provisional* only because it may
//! still grow past it. So every turn extent up to the end of the newest region the diarizer ran
//! (its *horizon*, [`Diarization::diarized_to`]) is final, and a word that ends by the horizon
//! has its speaker for good. A later word does not yet: a `final` carries it with no speaker
//! (protocol §3.4: `speaker` "when known"; the client assigns it from the `turn` events that
//! follow), and a checkpoint waits for it (`segments`).
//!
//! **Without a diarizer** (none configured, or one that reports no horizon) every word counts as
//! settled and, with no turns, keeps the speaker its `final` named.

use std::collections::HashMap;

use ot_engine_assemble::{
    Granularity, Segment, Turn, Word as AssembleWord, assign_speakers, resegment_by_speaker,
};

use crate::protocol::Word;
use crate::segments::FinalSegment;

/// The session's turns as the assembly reads them, and the diarizer's horizon.
#[derive(Debug, Default)]
pub(crate) struct Diarization {
    /// Every turn's newest extent, in the order the diarizer first sent it.
    turns: Vec<Turn>,
    /// `(speaker, start bits)` → index in `turns`: a provisional turn grows in place.
    index: HashMap<(u32, u64), usize>,
    /// Session seconds up to which the turns are final; `None` until a diarizer reports one.
    horizon: Option<f64>,
}

/// A generic speaker number as an assembly label: zero-padded, so the labels' code-point order
/// (the assembly's tie order) is the numbers' order.
fn label(speaker: u32) -> String {
    format!("{speaker:010}")
}

fn number(label: &str) -> Option<u32> {
    label.parse().ok()
}

impl Diarization {
    /// A `turn` event: a new turn, or a newer extent of one already sent.
    pub(crate) fn turn(&mut self, start: f64, end: f64, speaker: u32) {
        let key = (speaker, start.to_bits());
        if let Some(&i) = self.index.get(&key) {
            self.turns[i].end = end;
            return;
        }
        self.index.insert(key, self.turns.len());
        self.turns.push(Turn {
            start,
            end,
            speaker: label(speaker),
        });
    }

    /// A `speaker_relabel`: the turns of `from` are `to`'s from now on.
    pub(crate) fn relabel(&mut self, from: u32, to: u32) {
        let (from, to) = (label(from), label(to));
        for t in &mut self.turns {
            if t.speaker == from {
                t.speaker.clone_from(&to);
            }
        }
        self.index = self
            .turns
            .iter()
            .enumerate()
            .filter_map(|(i, t)| Some(((number(&t.speaker)?, t.start.to_bits()), i)))
            .collect();
    }

    /// The diarizer has run up to session second `t` (it only moves forward).
    pub(crate) fn diarized_to(&mut self, t: f64) {
        self.horizon = Some(self.horizon.map_or(t, |h| h.max(t)));
    }

    /// Whether a word ending at `end` has its final speaker.
    pub(crate) fn settled(&self, end: f64) -> bool {
        self.horizon.is_none_or(|h| end <= h)
    }

    /// Labels the settled words of a `final` in place, each with the speaker whose turns it
    /// overlaps most; returns the speaker of the whole `final` when every word is settled.
    /// With no turns yet nothing changes and the answer is `None`.
    pub(crate) fn label_final(&self, words: &mut [Word]) -> Option<u32> {
        if self.turns.is_empty() {
            return None;
        }
        let settled = words.iter().take_while(|w| self.settled(w.end)).count();
        let mut segment = assembled(&words[..settled])?;
        assign_speakers(
            std::slice::from_mut(&mut segment),
            &self.turns,
            Granularity::Word,
        );
        for (w, a) in words.iter_mut().zip(&segment.words) {
            w.speaker = a.speaker.as_deref().and_then(number);
        }
        if settled < words.len() {
            return None;
        }
        segment.speaker.as_deref().and_then(number)
    }

    /// One utterance as final segments: split where the speaker of its words changes, each
    /// piece and word with its speaker. With no turns the utterance is one segment whose words
    /// all take `fallback` (the speaker its `final`s named).
    pub(crate) fn segments(&self, words: &[Word], fallback: Option<u32>) -> Vec<FinalSegment> {
        let Some(mut segment) = assembled(words) else {
            return Vec::new();
        };
        if self.turns.is_empty() {
            let mut words = words.to_vec();
            for w in &mut words {
                w.speaker = fallback;
            }
            return vec![final_segment(words, fallback)];
        }
        assign_speakers(
            std::slice::from_mut(&mut segment),
            &self.turns,
            Granularity::Word,
        );
        resegment_by_speaker(vec![segment])
            .into_iter()
            .map(|piece| {
                let speaker = piece.speaker.as_deref().and_then(number);
                let words = piece.words.into_iter().map(wire).collect();
                final_segment(words, speaker)
            })
            .collect()
    }
}

/// The words as one assembly segment; `None` with no words.
fn assembled(words: &[Word]) -> Option<Segment> {
    let first = words.first()?;
    let last = words.last()?;
    let words: Vec<AssembleWord> = words
        .iter()
        .map(|w| AssembleWord::new(w.w.clone(), w.start, w.end, f64::from(w.conf)))
        .collect();
    Some(Segment::new(String::new(), first.start, last.end, words))
}

/// An assembled word back on the wire; its probability is the wire's f32 widened, so the
/// narrowing is exact.
fn wire(w: AssembleWord) -> Word {
    Word {
        speaker: w.speaker.as_deref().and_then(number),
        w: w.text,
        start: w.start,
        end: w.end,
        conf: w.probability as f32,
    }
}

/// A segment of `words` (never empty): the words joined by single spaces, the live text rule.
fn final_segment(words: Vec<Word>, speaker: Option<u32>) -> FinalSegment {
    FinalSegment {
        text: words
            .iter()
            .map(|w| w.w.trim())
            .collect::<Vec<_>>()
            .join(" "),
        start: words.first().map_or(0.0, |w| w.start),
        end: words.last().map_or(0.0, |w| w.end),
        speaker,
        words,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn word(w: &str, start: f64, end: f64) -> Word {
        Word {
            w: w.to_owned(),
            start,
            end,
            conf: 0.9,
            speaker: None,
        }
    }

    /// Speaker 1 to 2.0 s, speaker 2 from 2.0 s, diarized to `horizon`.
    fn two_speakers(horizon: f64) -> Diarization {
        let mut d = Diarization::default();
        d.turn(0.0, 1.0, 1);
        d.turn(0.0, 2.0, 1);
        d.turn(2.0, 2.5, 2);
        d.turn(2.0, 4.0, 2);
        d.diarized_to(horizon);
        d
    }

    fn speakers(words: &[Word]) -> Vec<Option<u32>> {
        words.iter().map(|w| w.speaker).collect()
    }

    #[test]
    fn settled_words_take_the_speaker_they_overlap_most() {
        let d = two_speakers(4.0);
        let mut words = vec![
            word("a", 0.5, 1.0),
            word("b", 1.6, 2.1),
            word("c", 1.9, 2.6),
        ];
        assert_eq!(d.label_final(&mut words), Some(1));
        assert_eq!(speakers(&words), [Some(1), Some(1), Some(2)]);
    }

    #[test]
    fn words_past_the_horizon_wait_for_their_turns() {
        let d = two_speakers(2.2);
        let mut words = vec![word("a", 0.5, 1.0), word("b", 2.1, 2.6)];
        assert_eq!(d.label_final(&mut words), None, "not every word is settled");
        assert_eq!(speakers(&words), [Some(1), None]);
    }

    #[test]
    fn with_no_turns_a_final_keeps_what_it_had() {
        let d = Diarization::default();
        let mut words = vec![word("a", 0.5, 1.0)];
        assert_eq!(d.label_final(&mut words), None);
        assert_eq!(speakers(&words), [None]);
        assert!(d.settled(100.0), "no diarizer: everything is settled");
    }

    #[test]
    fn an_utterance_splits_where_its_speaker_changes() {
        let d = two_speakers(4.0);
        let words = [
            word("hello", 0.5, 1.0),
            word("there", 1.2, 1.8),
            word("hi", 2.2, 2.6),
        ];
        let s = d.segments(&words, None);
        let got: Vec<_> = s
            .iter()
            .map(|s| (s.text.as_str(), s.start, s.end, s.speaker))
            .collect();
        assert_eq!(
            got,
            [
                ("hello there", 0.5, 1.8, Some(1)),
                ("hi", 2.2, 2.6, Some(2))
            ]
        );
        assert_eq!(speakers(&s[0].words), [Some(1), Some(1)]);
        assert_eq!(
            s[1].words[0].conf, 0.9,
            "the confidence survives the assembly"
        );
    }

    #[test]
    fn a_word_between_turns_takes_the_nearest_turn_as_in_batch() {
        let mut d = Diarization::default();
        d.turn(0.0, 1.0, 1);
        d.turn(5.0, 6.0, 2);
        d.diarized_to(6.0);
        let s = d.segments(&[word("x", 4.0, 4.5)], None);
        assert_eq!(s[0].speaker, Some(2));
    }

    #[test]
    fn with_no_turns_the_utterance_keeps_its_final_speaker() {
        let d = Diarization::default();
        let s = d.segments(&[word("a", 0.0, 0.5), word("b", 0.5, 1.0)], Some(3));
        assert_eq!(s.len(), 1);
        assert_eq!(s[0].speaker, Some(3));
        assert_eq!(speakers(&s[0].words), [Some(3), Some(3)]);
    }

    #[test]
    fn a_relabel_renames_the_turns_and_a_grown_turn_keeps_growing() {
        let mut d = two_speakers(10.0);
        d.relabel(2, 1);
        d.turn(2.0, 6.0, 1);
        let s = d.segments(&[word("a", 0.5, 1.0), word("b", 5.0, 5.5)], None);
        assert_eq!(s.len(), 1, "one speaker now: {s:?}");
        assert_eq!(s[0].speaker, Some(1));
    }

    #[test]
    fn the_horizon_only_moves_forward() {
        let mut d = Diarization::default();
        d.diarized_to(3.0);
        d.diarized_to(1.0);
        assert!(d.settled(3.0));
        assert!(!d.settled(3.1));
    }
}
