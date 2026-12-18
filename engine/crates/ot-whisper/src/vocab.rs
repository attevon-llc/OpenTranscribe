//! The special token ids the search rules need.
//!
//! The ids come from the model manifest. The derived ids follow CTranslate2, which is
//! what the baseline runs: the first timestamp token is `<|notimestamps|>` + 1 and the last is
//! the last id of the vocabulary (`src/models/whisper.cc:333-334` at v4.8.4).

use thiserror::Error;

/// A vocabulary layout that the Whisper search rules cannot work with.
#[derive(Debug, Error, PartialEq, Eq)]
pub enum VocabError {
    /// The ids are not in Whisper's order: text, eot, sot, ..., `<|notimestamps|>`, timestamps.
    #[error("special token ids out of Whisper order: {0}")]
    Layout(&'static str),
}

/// Special token ids of one Whisper vocabulary.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct SpecialTokens {
    /// `<|endoftext|>`: the end id of every search, and the first id after the text tokens.
    pub eot: u32,
    /// `<|startoftranscript|>`.
    pub sot: u32,
    /// `<|nospeech|>` (or `<|nocaptions|>` in older vocabularies).
    pub no_speech: u32,
    /// `<|notimestamps|>`.
    pub no_timestamps: u32,
    /// The first timestamp token, `<|0.00|>`.
    pub timestamp_begin: u32,
    /// The last timestamp token, which is the last id of the vocabulary.
    pub timestamp_end: u32,
}

impl SpecialTokens {
    /// Builds the layout from the manifest ids and the vocabulary size.
    ///
    /// # Errors
    ///
    /// [`VocabError::Layout`] when the ids are not in Whisper's order or no timestamp token
    /// follows `<|notimestamps|>`.
    pub fn new(
        eot: u32,
        sot: u32,
        no_speech: u32,
        no_timestamps: u32,
        vocab_size: u32,
    ) -> Result<Self, VocabError> {
        if !(eot < sot && sot < no_speech && no_speech < no_timestamps) {
            return Err(VocabError::Layout(
                "need eot < sot < no_speech < no_timestamps",
            ));
        }
        if no_timestamps.saturating_add(1) >= vocab_size {
            return Err(VocabError::Layout(
                "no timestamp token after <|notimestamps|>",
            ));
        }
        Ok(Self {
            eot,
            sot,
            no_speech,
            no_timestamps,
            timestamp_begin: no_timestamps + 1,
            timestamp_end: vocab_size - 1,
        })
    }

    /// The vocabulary size, one past the last timestamp token.
    #[must_use]
    pub(crate) fn vocab_size(&self) -> usize {
        self.timestamp_end as usize + 1
    }

    /// Whether `token` is a timestamp token.
    #[must_use]
    pub(crate) fn is_timestamp(&self, token: u32) -> bool {
        token >= self.timestamp_begin
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn timestamps_follow_no_timestamps_and_end_the_vocabulary() {
        // large-v3: eot 50257, sot 50258, nospeech 50363, notimestamps 50364, 51866 ids.
        let special = SpecialTokens::new(50257, 50258, 50363, 50364, 51866).unwrap();
        assert_eq!(special.timestamp_begin, 50365);
        assert_eq!(special.timestamp_end, 51865);
        assert_eq!(special.vocab_size(), 51866);
        assert!(special.is_timestamp(50365));
        assert!(!special.is_timestamp(50364));
    }

    #[test]
    fn out_of_order_ids_are_rejected() {
        assert!(SpecialTokens::new(10, 9, 11, 12, 20).is_err());
        assert!(SpecialTokens::new(10, 11, 12, 13, 14).is_err());
    }
}
