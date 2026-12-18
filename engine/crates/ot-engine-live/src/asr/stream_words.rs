//! What one session of the streaming engine says about its stream's tokens: `final` words the
//! moment they are complete, the incomplete last word as the `partial`, and the rest with `eou`
//! when the stream ends. Pure and deterministic; [`super::streaming`] runs it on its tick.
//!
//! A greedy transducer never revises a token it emitted, so a word is complete as soon as the
//! next word's first token arrives (`StreamWords`): it is sent as
//! `final` at once and never appears in a later `partial`. Tokens become words by the batch
//! Parakeet rule ([`ot_engine_asr::parakeet::words::words_from_tokens`]), not a second copy of it.

use ot_engine_asr::Word as AsrWord;
use ot_engine_asr::calibration::MIN_WORD_S;
use ot_engine_asr::parakeet::words::{Token, words_from_tokens};

use crate::clock::SessionTime;
use crate::protocol::{ServerEvent, Word};

/// The utterance state of one session's stream.
#[derive(Debug, Default)]
pub(crate) struct StreamWords {
    utt: u64,
    rev: u64,
    /// Words of the utterance already sent as `final`.
    sent: usize,
    /// The text of the partial on the client's screen, if one is shown.
    shown: Option<String>,
    /// Session seconds of the stream's first sample.
    origin_s: f64,
    /// The model's constant word-time bias, seconds, added to every word (the streaming set's
    /// `timing_offset_ms` at the session's lookahead).
    offset_s: f64,
}

impl StreamWords {
    /// The first utterance, on a stream that starts at session second 0.
    #[cfg(test)]
    #[must_use]
    pub(crate) fn new() -> Self {
        Self::default()
    }

    /// [`Self::new`], with every word time shifted by `offset_ms` (clamped at the stream's start,
    /// a word keeping [`MIN_WORD_S`]), as a batch backend applies its descriptor's offset.
    #[must_use]
    pub(crate) fn with_offset_ms(offset_ms: i32) -> Self {
        Self {
            offset_s: f64::from(offset_ms) / 1000.0,
            ..Self::default()
        }
    }

    /// A new stream (after an end) starts at session second `origin_s`.
    pub(crate) const fn restart(&mut self, origin_s: f64) {
        self.origin_s = origin_s;
    }

    /// The stream holds `tokens` (seconds from its start) with audio up to `at`: the newly
    /// complete words as one `final`, then the tail as a `partial` when it changed.
    pub(crate) fn update(
        &mut self,
        tokens: &[Token],
        at: SessionTime,
    ) -> Vec<(ServerEvent, SessionTime)> {
        let words = words_from_tokens(tokens);
        let complete = words.len().saturating_sub(1).max(self.sent);
        let mut events = Vec::new();
        self.finals(
            &words[self.sent.min(words.len())..complete.min(words.len())],
            false,
            &mut events,
        );
        let tail = &words[complete.min(words.len())..];
        let text = text_of(tail);
        let changed = match &self.shown {
            Some(shown) => *shown != text,
            None => !tail.is_empty(),
        };
        if changed {
            self.rev += 1;
            self.shown = (!tail.is_empty()).then(|| text.clone());
            events.push((
                ServerEvent::Partial {
                    utt: self.utt,
                    rev: self.rev,
                    text,
                    words: tail.iter().map(|w| self.wire(w)).collect(),
                },
                at,
            ));
        }
        events
    }

    /// The stream ended with `tokens`: every word not yet sent is `final` with `eou`, and the
    /// next stream is a new utterance. An utterance with no word ends silently.
    pub(crate) fn end(&mut self, tokens: &[Token]) -> Vec<(ServerEvent, SessionTime)> {
        let words = words_from_tokens(tokens);
        let mut events = Vec::new();
        self.finals(&words[self.sent.min(words.len())..], true, &mut events);
        if self.sent > 0 {
            self.utt += 1;
        }
        self.rev = 0;
        self.sent = 0;
        self.shown = None;
        events
    }

    fn finals(
        &mut self,
        words: &[AsrWord],
        eou: bool,
        events: &mut Vec<(ServerEvent, SessionTime)>,
    ) {
        if words.is_empty() && !(eou && self.sent > 0) {
            return;
        }
        let wire: Vec<Word> = words.iter().map(|w| self.wire(w)).collect();
        let at = wire
            .last()
            .map_or(SessionTime::default(), |w| SessionTime::from_seconds(w.end));
        events.push((
            ServerEvent::Final {
                utt: self.utt,
                idx: self.sent as u64,
                words: wire,
                speaker: None,
                eou,
            },
            at,
        ));
        self.sent += words.len();
    }

    fn wire(&self, w: &AsrWord) -> Word {
        let start = (w.start_s + self.offset_s).max(0.0);
        let end = (w.end_s + self.offset_s).max(start + MIN_WORD_S);
        Word {
            w: w.text.trim().to_owned(),
            start: self.origin_s + start,
            end: self.origin_s + end,
            conf: w.probability,
            speaker: None,
        }
    }
}

fn text_of(words: &[AsrWord]) -> String {
    words
        .iter()
        .map(|w| w.text.trim())
        .collect::<Vec<_>>()
        .join(" ")
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tok(text: &str, start: f64) -> Token {
        Token {
            text: text.to_owned(),
            start_s: start,
            end_s: start + 0.08,
            confidence: 0.9,
        }
    }

    fn texts(events: &[(ServerEvent, SessionTime)]) -> Vec<String> {
        events
            .iter()
            .map(|(e, _)| match e {
                ServerEvent::Partial { text, .. } => format!("partial:{text}"),
                ServerEvent::Final {
                    words, eou, idx, ..
                } => format!(
                    "final@{idx}:{}{}",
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
    fn a_word_is_final_when_the_next_word_starts_and_never_shows_again_as_partial() {
        let mut s = StreamWords::new();
        // A chunk boundary falls inside "hello" (`he` | `llo`).
        let mut tokens = vec![tok(" he", 0.0)];
        assert_eq!(
            texts(&s.update(&tokens, SessionTime(8_000))),
            ["partial:he"]
        );
        tokens.push(tok("llo", 0.08));
        assert_eq!(
            texts(&s.update(&tokens, SessionTime(16_000))),
            ["partial:hello"]
        );
        tokens.extend([tok(" there", 0.4), tok(",", 0.5)]);
        let events = s.update(&tokens, SessionTime(24_000));
        assert_eq!(texts(&events), ["final@0:hello", "partial:there,"]);
        // Nothing new: nothing is said again.
        assert!(s.update(&tokens, SessionTime(32_000)).is_empty());
        tokens.push(tok(" friend", 0.9));
        let events = s.update(&tokens, SessionTime(40_000));
        assert_eq!(texts(&events), ["final@1:there,", "partial:friend"]);
        for (e, _) in &events {
            if let ServerEvent::Partial { words, .. } = e {
                assert!(words.iter().all(|w| w.w != "hello" && w.w != "there,"));
            }
        }
    }

    #[test]
    fn the_words_are_the_batch_assembly_of_the_same_tokens() {
        let tokens = [
            tok(" Hel", 0.0),
            tok("lo", 0.1),
            tok(".", 0.2),
            tok(" ok", 0.5),
        ];
        let mut s = StreamWords::new();
        let mut streamed: Vec<Word> = Vec::new();
        for n in 1..=tokens.len() {
            for (e, _) in s.update(&tokens[..n], SessionTime(0)) {
                if let ServerEvent::Final { words, .. } = e {
                    streamed.extend(words);
                }
            }
        }
        for (e, _) in s.end(&tokens) {
            if let ServerEvent::Final { words, .. } = e {
                streamed.extend(words);
            }
        }
        let batch: Vec<String> = words_from_tokens(&tokens)
            .iter()
            .map(|w| w.text.trim().to_owned())
            .collect();
        let got: Vec<String> = streamed.iter().map(|w| w.w.clone()).collect();
        assert_eq!(got, batch);
    }

    #[test]
    fn the_end_flushes_the_tail_with_eou_and_the_next_stream_is_a_new_utterance_at_its_origin() {
        let mut s = StreamWords::new();
        let tokens = [tok(" one", 0.0), tok(" two", 0.5)];
        s.update(&tokens, SessionTime(16_000));
        assert_eq!(texts(&s.end(&tokens)), ["final@1:two:eou"]);
        s.restart(10.0);
        let events = s.update(&[tok(" three", 0.25), tok(" four", 0.6)], SessionTime(0));
        match &events[0].0 {
            ServerEvent::Final {
                utt, idx, words, ..
            } => {
                assert_eq!((*utt, *idx), (1, 0));
                assert!((words[0].start - 10.25).abs() < 1e-9, "{}", words[0].start);
            }
            other => panic!("{other:?}"),
        }
    }

    fn final_words(events: &[(ServerEvent, SessionTime)]) -> Vec<Word> {
        events
            .iter()
            .filter_map(|(e, _)| match e {
                ServerEvent::Final { words, .. } => Some(words.clone()),
                _ => None,
            })
            .flatten()
            .collect()
    }

    /// The set's measured bias moves every word earlier, from the stream's origin, and a word
    /// pushed against the stream's start keeps a length.
    #[test]
    fn the_timing_offset_shifts_every_word_and_clamps_at_the_stream_start() {
        let mut s = StreamWords::with_offset_ms(-290);
        s.restart(10.0);
        let tokens = [tok(" early", 0.1), tok(" late", 1.0), tok(" next", 2.0)];
        let words = final_words(&s.update(&tokens, SessionTime(0)));
        assert_eq!(words.len(), 2, "{words:?}");
        assert!((words[0].start - 10.0).abs() < 1e-9, "{}", words[0].start);
        assert!(words[0].end > words[0].start);
        assert!((words[1].start - 10.71).abs() < 1e-9, "{}", words[1].start);
        assert!((words[1].end - 10.79).abs() < 1e-9, "{}", words[1].end);
        let plain = final_words(&StreamWords::new().update(&tokens, SessionTime(0)));
        assert!((plain[1].start - 1.0).abs() < 1e-9, "{}", plain[1].start);
    }

    #[test]
    fn a_silent_stream_ends_without_an_event_and_keeps_its_utterance_number() {
        let mut s = StreamWords::new();
        assert!(s.update(&[], SessionTime(8_000)).is_empty());
        assert!(s.end(&[]).is_empty());
        let events = s.update(&[tok(" a", 0.0), tok(" b", 0.2)], SessionTime(0));
        assert!(matches!(events[0].0, ServerEvent::Final { utt: 0, .. }));
    }
}
