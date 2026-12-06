//! The splitter for text punkt cannot read: sentence-ending punctuation, then the whitespace
//! after it.
//!
//! A boundary is the position after a Latin `.`, `!` or `?` that is followed by whitespace (the
//! whitespace is the separator, so `3.14` and `Dr.Chen` do not split), or the position after a
//! terminator of [`super::language::FOREIGN_TERMINATORS`], with whatever whitespace follows it.
//! The second kind needs no whitespace at all: the scripts that use those terminators write none.
//! Pieces that are blank are dropped; the rest keep their own leading and trailing whitespace
//! except at the separators, as splitting the string on the pattern leaves them.
//!
//! This is `re.split(r"(?<=[.!?])\s+|(?<=[。！？…‥।॥])\s*", text)` over a text that is a `str`,
//! so a space is Python's: Unicode `White_Space` plus the four separator controls `U+001C` to
//! `U+001F`, which `str.isspace` counts and `char::is_whitespace` does not.

use super::language::FOREIGN_TERMINATORS;

/// Python's `str.isspace` for one character.
pub(super) fn is_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

/// The non-blank pieces of `text`, as `(start, end)` in code points.
pub(super) fn spans(text: &str) -> Vec<(usize, usize)> {
    let chars: Vec<char> = text.chars().collect();
    let mut out = Vec::new();
    let mut piece_start = 0;
    let mut at = 1;
    while at <= chars.len() {
        let before = chars[at - 1];
        let latin = matches!(before, '.' | '!' | '?');
        let foreign = FOREIGN_TERMINATORS.contains(&before);
        // Counted only after a terminator: a text of a million spaces must stay linear.
        let blank_run = if latin || foreign {
            chars[at..].iter().take_while(|c| is_space(**c)).count()
        } else {
            0
        };
        let separator_end = if (latin && blank_run > 0) || foreign {
            Some(at + blank_run)
        } else {
            None
        };
        match separator_end {
            Some(end) => {
                push_piece(&chars, piece_start, at, &mut out);
                piece_start = end;
                at = end.max(at + 1);
            }
            None => at += 1,
        }
    }
    push_piece(&chars, piece_start, chars.len(), &mut out);
    out
}

fn push_piece(chars: &[char], start: usize, end: usize, out: &mut Vec<(usize, usize)>) {
    if chars[start..end].iter().any(|c| !is_space(*c)) {
        out.push((start, end));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn pieces(text: &str) -> Vec<String> {
        let chars: Vec<char> = text.chars().collect();
        spans(text)
            .into_iter()
            .map(|(a, b)| chars[a..b].iter().collect())
            .collect()
    }

    #[test]
    fn a_latin_stop_splits_only_before_whitespace() {
        assert_eq!(
            pieces("It is 3.14 now. Done!"),
            ["It is 3.14 now.", "Done!"]
        );
        assert_eq!(pieces("a.b"), ["a.b"]);
    }

    #[test]
    fn ideographic_terminators_split_without_whitespace() {
        assert_eq!(pieces("一句。二句！三句？"), ["一句。", "二句！", "三句？"]);
        assert_eq!(pieces("一句。 二句。"), ["一句。", "二句。"]);
    }

    #[test]
    fn blank_pieces_are_dropped() {
        assert!(pieces("   ").is_empty());
        assert!(pieces("").is_empty());
        assert_eq!(pieces("。。 ！！"), ["。", "。", "！", "！"]);
    }

    #[test]
    fn a_piece_keeps_the_whitespace_that_is_not_a_separator() {
        assert_eq!(pieces("  \n 你好。 再见。  "), ["  \n 你好。", "再见。"]);
    }

    #[test]
    fn the_separator_controls_are_spaces_as_in_python() {
        assert_eq!(pieces("一。\u{1c}二。"), ["一。", "二。"]);
        assert!(is_space('\u{85}') && is_space('\u{1f}') && !is_space('a'));
    }

    #[test]
    fn offsets_count_code_points() {
        assert_eq!(spans("é。b。"), [(0, 2), (2, 4)]);
    }
}
