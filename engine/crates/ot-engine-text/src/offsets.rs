//! UTF-8 byte offsets to Unicode code point offsets, for every span producer.
//!
//! The contract's offsets are code points (Python `str` indices), never UTF-8 bytes: Python
//! slices `text[start:end]` with them. Rust string searches (regexes, `str::find`) report byte
//! offsets, so a span producer converts through `CodePointIndex` before a span leaves the
//! engine. The tokenizer does not need it: `tokenizers` reports code point offsets itself
//! (`Tokenizer::encode_batch_char_offsets`).

#[cfg(any(test, feature = "test-fakes"))]
use std::ops::Range;

/// The byte offset of every code point of one text, for conversions in both directions.
#[derive(Debug, Clone)]
pub(crate) struct CodePointIndex {
    /// `starts[i]` is the byte offset of code point `i`; the last entry is the text's length.
    starts: Vec<usize>,
}

impl CodePointIndex {
    /// The index of `text`.
    #[must_use]
    pub(crate) fn new(text: &str) -> Self {
        let mut starts: Vec<usize> = text.char_indices().map(|(b, _)| b).collect();
        starts.push(text.len());
        Self { starts }
    }

    /// The text's length in code points.
    #[cfg(test)]
    #[must_use]
    pub(crate) fn len(&self) -> usize {
        self.starts.len() - 1
    }

    /// The code point offset of a byte offset; `None` inside a character or past the end.
    #[cfg(any(test, feature = "test-fakes"))]
    #[must_use]
    pub(crate) fn code_point(&self, byte: usize) -> Option<usize> {
        self.starts.binary_search(&byte).ok()
    }

    /// The byte offset of a code point offset; `None` past the end.
    #[must_use]
    pub(crate) fn byte(&self, code_point: usize) -> Option<usize> {
        self.starts.get(code_point).copied()
    }

    /// A byte range as a code point range; `None` when either end is not a character boundary
    /// of this text or the range is reversed.
    #[cfg(any(test, feature = "test-fakes"))]
    #[must_use]
    pub(crate) fn span(&self, bytes: Range<usize>) -> Option<Range<usize>> {
        let start = self.code_point(bytes.start)?;
        let end = self.code_point(bytes.end)?;
        (start <= end).then_some(start..end)
    }
}

#[cfg(test)]
mod tests {
    use proptest::prelude::*;

    use super::*;

    #[test]
    fn mixed_width_characters_map_to_python_indices() {
        // Python: "Zoë 😀 東京".index("東") == 6; the UTF-8 byte offset is 10.
        let text = "Zo\u{eb} \u{1F600} \u{6771}\u{4eac}";
        let ix = CodePointIndex::new(text);
        let byte = text.find('\u{6771}').unwrap();
        assert_eq!((byte, ix.code_point(byte)), (10, Some(6)));
        assert_eq!(ix.span(byte..text.len()), Some(6..8));
        assert_eq!(ix.len(), 8);
        // Inside the emoji is not a boundary.
        assert_eq!(ix.code_point(6), None);
    }

    proptest! {
        #![proptest_config(ProptestConfig::with_cases(512))]

        /// Any Unicode text: every byte boundary maps to the number of code points before it, and
        /// back.
        #[test]
        fn offsets_are_code_points_over_random_unicode(text in "\\PC{0,64}") {
            let ix = CodePointIndex::new(&text);
            prop_assert_eq!(ix.len(), text.chars().count());
            for (cp, (byte, _)) in text.char_indices().enumerate() {
                prop_assert_eq!(ix.code_point(byte), Some(cp));
                prop_assert_eq!(ix.byte(cp), Some(byte));
            }
            prop_assert_eq!(ix.code_point(text.len()), Some(ix.len()));
            for byte in (0..text.len()).filter(|b| !text.is_char_boundary(*b)) {
                prop_assert_eq!(ix.code_point(byte), None);
            }
        }

        /// A substring found by a byte search slices back out with Python's code point indices.
        #[test]
        fn a_found_span_slices_the_same_text(
            text in "\\PC{0,40}",
            a in 0usize..40,
            len in 0usize..10,
        ) {
            let chars: Vec<char> = text.chars().collect();
            let a = a.min(chars.len());
            let b = (a + len).min(chars.len());
            let needle: String = chars[a..b].iter().collect();
            let byte = text.find(&needle).unwrap();
            let span = CodePointIndex::new(&text).span(byte..byte + needle.len()).unwrap();
            let sliced: String = chars[span.clone()].iter().collect();
            prop_assert_eq!(sliced, needle);
        }
    }
}
