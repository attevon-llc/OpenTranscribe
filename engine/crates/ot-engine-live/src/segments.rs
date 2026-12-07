//! The final segments of a session, as the batch hand-off reads them (`SessionEnded.tail_segments`).
//!
//! `final` events append committed words to an utterance; this log folds them back into one
//! segment per utterance and follows `speaker_relabel`, the only way a speaker number changes
//! (protocol §3.4), so the segments carry the numbers the client ended with.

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

#[derive(Debug, Default)]
struct Utterance {
    words: Vec<Word>,
    speaker: Option<u32>,
}

/// Folds `final` and `speaker_relabel` events into segments.
#[derive(Debug, Default)]
pub struct SegmentLog {
    utterances: BTreeMap<u64, Utterance>,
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
                ..
            } => {
                let u = self.utterances.entry(*utt).or_default();
                u.words
                    .truncate(usize::try_from(*idx).unwrap_or(usize::MAX));
                u.words.extend(words.iter().cloned());
                if speaker.is_some() {
                    u.speaker = *speaker;
                }
            }
            ServerEvent::SpeakerRelabel { from, to, .. } => {
                for u in self.utterances.values_mut() {
                    if u.speaker == Some(*from) {
                        u.speaker = Some(*to);
                    }
                }
            }
            _ => {}
        }
    }

    /// The segments in utterance order; an utterance with no words is left out.
    #[must_use]
    pub fn segments(&self) -> Vec<FinalSegment> {
        self.utterances
            .values()
            .filter_map(|u| {
                let first = u.words.first()?;
                let last = u.words.last()?;
                Some(FinalSegment {
                    text: u
                        .words
                        .iter()
                        .map(|w| w.w.trim())
                        .collect::<Vec<_>>()
                        .join(" "),
                    start: first.start,
                    end: last.end,
                    speaker: u.speaker,
                    words: u.words.clone(),
                })
            })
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

    #[test]
    fn finals_of_one_utterance_become_one_segment() {
        let mut log = SegmentLog::default();
        log.record(&fin(0, 0, vec![word(" hello", 0.0, 0.4)], Some(0)));
        log.record(&fin(0, 1, vec![word(" there", 0.4, 0.9)], None));
        log.record(&fin(1, 0, vec![word("hi", 1.0, 1.2)], Some(1)));
        let s = log.segments();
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
            log.segments().iter().map(|s| s.speaker).collect::<Vec<_>>(),
            [Some(2), Some(2)]
        );
    }
}
