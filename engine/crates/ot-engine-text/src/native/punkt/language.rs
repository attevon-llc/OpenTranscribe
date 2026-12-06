//! Which splitter reads a text: the language label, then the text itself.
//!
//! A language NLTK ships a `punkt_tab` model for is split by that model. For any other label the
//! text decides: a script written without spaces between words (CJK, Thai, Lao, Myanmar, Khmer)
//! or a terminator no model knows (the danda, the two-dot and three-dot ellipsis characters)
//! goes to [`super::fallback`], because an English model would return it as one sentence;
//! anything else is split by the English model. Hangul is not in the no-space set: Korean has
//! spaces, and the English model handles its ASCII full stops.

use std::ops::RangeInclusive;

/// ISO 639-1 code to the `punkt_tab` directory of NLTK's model for it.
pub(super) const LANGUAGES: [(&str, &str); 18] = [
    ("cs", "czech"),
    ("da", "danish"),
    ("nl", "dutch"),
    ("en", "english"),
    ("et", "estonian"),
    ("fi", "finnish"),
    ("fr", "french"),
    ("de", "german"),
    ("el", "greek"),
    ("it", "italian"),
    ("no", "norwegian"),
    ("pl", "polish"),
    ("pt", "portuguese"),
    ("ru", "russian"),
    ("sl", "slovene"),
    ("es", "spanish"),
    ("sv", "swedish"),
    ("tr", "turkish"),
];

/// The model directory of a language label, `None` for a label NLTK has no model for.
pub(super) fn model_dir(language: &str) -> Option<&'static str> {
    LANGUAGES
        .iter()
        .find_map(|(code, dir)| (*code == language).then_some(*dir))
}

/// Scripts written without spaces between words.
const NO_SPACE_SCRIPTS: [RangeInclusive<char>; 9] = [
    '\u{3040}'..='\u{30ff}', // hiragana, katakana
    '\u{3400}'..='\u{4dbf}', // CJK extension A
    '\u{4e00}'..='\u{9fff}', // CJK unified ideographs
    '\u{f900}'..='\u{faff}', // CJK compatibility ideographs
    '\u{ff66}'..='\u{ff9f}', // halfwidth katakana
    '\u{0e00}'..='\u{0e7f}', // Thai
    '\u{0e80}'..='\u{0eff}', // Lao
    '\u{1000}'..='\u{109f}', // Myanmar
    '\u{1780}'..='\u{17ff}', // Khmer
];

/// Terminators of scripts no model reads: the ideographic full stop, the fullwidth `!` and `?`,
/// the danda and double danda, and the ellipsis characters.
pub(super) const FOREIGN_TERMINATORS: [char; 7] = [
    '\u{3002}', '\u{ff01}', '\u{ff1f}', '\u{0964}', '\u{0965}', '\u{2026}', '\u{2025}',
];

/// Whether `c` is a letter of a script written without spaces.
pub(super) fn is_no_space_script(c: char) -> bool {
    NO_SPACE_SCRIPTS.iter().any(|r| r.contains(&c))
}

/// Whether a punkt model is a sensible splitter for `text` under the label `language` (empty
/// for an unknown language): a labelled language always is, an unlabelled or unmapped one is
/// unless the text is in a script punkt cannot read.
pub(super) fn punkt_can_read(text: &str, language: &str) -> bool {
    model_dir(language).is_some()
        || !text
            .chars()
            .any(|c| is_no_space_script(c) || FOREIGN_TERMINATORS.contains(&c))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_labelled_language_is_always_read_by_its_model() {
        assert!(punkt_can_read("团队发布了产品。", "en"));
        assert!(punkt_can_read("チームは出荷しました。", "de"));
    }

    #[test]
    fn an_unmapped_label_goes_by_the_text() {
        assert!(punkt_can_read("Dr. Smith went home. He ran.", "xx"));
        assert!(punkt_can_read("Dr. Smith went home. He ran.", ""));
        assert!(!punkt_can_read("团队发布了产品。", "zh"));
        assert!(!punkt_can_read("ทีมส่งมอบ ดาน่าแสดงความกังวล", ""));
        assert!(!punkt_can_read("हम सहमत हुए। ठीक है", "hi"));
        assert!(!punkt_can_read("Wait… then it ended", "xx"));
    }

    #[test]
    fn korean_is_written_with_spaces_and_stays_with_punkt() {
        assert!(punkt_can_read("팀은 화요일에 출시했습니다. 다나가", "ko"));
    }

    #[test]
    fn the_eighteen_models_are_the_ones_nltk_ships() {
        assert_eq!(model_dir("de"), Some("german"));
        assert_eq!(model_dir("no"), Some("norwegian"));
        assert_eq!(model_dir("zh"), None);
        assert_eq!(model_dir(""), None);
    }
}
