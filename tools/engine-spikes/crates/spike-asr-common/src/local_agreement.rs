//! LocalAgreement-n commit policy of Macháček et al. 2023, "Turning Whisper into Real-Time
//! Transcription System" (whisper_streaming's `HypothesisBuffer`), for the S6b re-decode
//! prototype. A word is committed once two consecutive decodes of the growing audio buffer
//! agree on it; everything after the first disagreement stays tentative.
//!
//! This is n = 2, the plan's choice. Words carry absolute times (seconds from session start).

/// A word with absolute times.
#[derive(Debug, Clone, PartialEq)]
pub struct TimedWord {
    /// Word text.
    pub text: String,
    /// Start in seconds from session start.
    pub start: f64,
    /// End in seconds from session start.
    pub end: f64,
}

/// Longest committed-tail / new-head overlap trimmed as a repeated n-gram.
const MAX_OVERLAP_WORDS: usize = 5;
/// Words starting before the last commit by more than this are already committed.
const COMMIT_SLACK_S: f64 = 0.1;
/// A new hypothesis whose first word starts within this of the last commit may repeat it.
const OVERLAP_WINDOW_S: f64 = 1.0;

/// The hypothesis buffer: committed words still inside the audio buffer, the previous
/// tentative tail, and the newest decode.
#[derive(Debug, Default)]
pub struct LocalAgreement {
    committed_in_buffer: Vec<TimedWord>,
    previous: Vec<TimedWord>,
    new: Vec<TimedWord>,
    last_committed_time: f64,
}

impl LocalAgreement {
    /// An empty buffer.
    #[must_use]
    pub fn new() -> Self {
        Self::default()
    }

    /// Offers the newest decode (`words`, absolute times).
    pub fn insert(&mut self, words: &[TimedWord]) {
        self.new = words
            .iter()
            .filter(|w| w.start > self.last_committed_time - COMMIT_SLACK_S)
            .cloned()
            .collect();
        let near_commit = self
            .new
            .first()
            .is_some_and(|w| (w.start - self.last_committed_time).abs() < OVERLAP_WINDOW_S);
        if !near_commit || self.committed_in_buffer.is_empty() {
            return;
        }
        let max = self
            .committed_in_buffer
            .len()
            .min(self.new.len())
            .min(MAX_OVERLAP_WORDS);
        for n in 1..=max {
            let tail = &self.committed_in_buffer[self.committed_in_buffer.len() - n..];
            let head = &self.new[..n];
            if tail.iter().zip(head).all(|(a, b)| a.text == b.text) {
                self.new.drain(..n);
                break;
            }
        }
    }

    /// Commits the longest common prefix of the previous and the newest decode and returns the
    /// newly committed words; the rest of the newest decode becomes the tentative tail.
    pub fn flush(&mut self) -> Vec<TimedWord> {
        let mut commit = Vec::new();
        while let (Some(new), Some(old)) = (self.new.first(), self.previous.first()) {
            if new.text != old.text {
                break;
            }
            self.last_committed_time = new.end;
            commit.push(self.new.remove(0));
            self.previous.remove(0);
        }
        self.previous = std::mem::take(&mut self.new);
        self.committed_in_buffer.extend(commit.iter().cloned());
        commit
    }

    /// The tentative tail (not yet committed words of the latest decode).
    #[must_use]
    pub fn tentative(&self) -> &[TimedWord] {
        &self.previous
    }

    /// Commits the tentative tail as is (endpoint reached) and returns it.
    pub fn finish(&mut self) -> Vec<TimedWord> {
        let tail = std::mem::take(&mut self.previous);
        if let Some(last) = tail.last() {
            self.last_committed_time = last.end;
        }
        self.committed_in_buffer.extend(tail.iter().cloned());
        tail
    }

    /// Time of the last committed word's end.
    #[must_use]
    pub fn last_committed_time(&self) -> f64 {
        self.last_committed_time
    }

    /// Drops committed words that end before `time` (the audio buffer was trimmed there).
    pub fn forget_committed_before(&mut self, time: f64) {
        self.committed_in_buffer.retain(|w| w.end >= time);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn w(text: &str, start: f64, end: f64) -> TimedWord {
        TimedWord {
            text: text.to_owned(),
            start,
            end,
        }
    }

    fn texts(words: &[TimedWord]) -> Vec<&str> {
        words.iter().map(|w| w.text.as_str()).collect()
    }

    #[test]
    fn a_word_is_committed_only_after_two_decodes_agree() {
        let mut la = LocalAgreement::new();
        la.insert(&[w("hello", 0.0, 0.4), w("wor", 0.5, 0.7)]);
        assert!(la.flush().is_empty(), "first decode commits nothing");
        la.insert(&[
            w("hello", 0.0, 0.4),
            w("world", 0.5, 0.9),
            w("again", 1.0, 1.3),
        ]);
        assert_eq!(texts(&la.flush()), ["hello"]);
        assert_eq!(texts(la.tentative()), ["world", "again"]);
        la.insert(&[
            w("world", 0.5, 0.9),
            w("again", 1.0, 1.3),
            w("now", 1.4, 1.6),
        ]);
        assert_eq!(texts(&la.flush()), ["world", "again"]);
        assert_eq!(la.last_committed_time(), 1.3);
    }

    #[test]
    fn already_committed_words_in_a_later_decode_are_dropped() {
        let mut la = LocalAgreement::new();
        la.insert(&[w("a", 0.0, 0.2), w("b", 0.3, 0.5)]);
        la.flush();
        la.insert(&[w("a", 0.0, 0.2), w("b", 0.3, 0.5), w("c", 0.6, 0.8)]);
        assert_eq!(texts(&la.flush()), ["a", "b"]);
        // the buffer still starts at 0, so the next decode repeats a and b
        la.insert(&[
            w("a", 0.0, 0.2),
            w("b", 0.3, 0.5),
            w("c", 0.6, 0.8),
            w("d", 0.9, 1.1),
        ]);
        assert_eq!(texts(&la.flush()), ["c"]);
    }

    #[test]
    fn a_repeated_ngram_at_the_commit_boundary_is_trimmed() {
        let mut la = LocalAgreement::new();
        la.insert(&[w("see", 0.0, 0.2), w("you", 0.3, 0.5)]);
        la.flush();
        la.insert(&[w("see", 0.0, 0.2), w("you", 0.3, 0.5)]);
        assert_eq!(texts(&la.flush()), ["see", "you"]);
        // a later decode re-emits the committed tail with slightly shifted times
        la.insert(&[
            w("see", 0.35, 0.55),
            w("you", 0.5, 0.7),
            w("soon", 0.8, 1.0),
        ]);
        la.flush();
        la.insert(&[w("soon", 0.8, 1.0), w("then", 1.1, 1.3)]);
        assert_eq!(texts(&la.flush()), ["soon"]);
    }

    #[test]
    fn finish_commits_the_tentative_tail() {
        let mut la = LocalAgreement::new();
        la.insert(&[w("bye", 0.0, 0.3)]);
        la.flush();
        la.insert(&[w("bye", 0.0, 0.3), w("now", 0.4, 0.6)]);
        la.flush();
        assert_eq!(texts(&la.finish()), ["now"]);
        assert!(la.tentative().is_empty());
        assert_eq!(la.last_committed_time(), 0.6);
    }
}
