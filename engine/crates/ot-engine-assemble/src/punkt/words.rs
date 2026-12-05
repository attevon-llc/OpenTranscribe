//! Word tokenization and the properties of a Punkt token (`PunktLanguageVars.word_tokenize`,
//! `PunktToken`).

use super::decimal_digits::RUN_STARTS;
use crate::text::py_strip;

/// A token with the annotations the two passes add.
#[derive(Debug, Clone)]
pub(super) struct Token {
    pub(super) text: String,
    /// The lower-cased token with numbers replaced by `##number##`.
    pub(super) kind: String,
    pub(super) period_final: bool,
    pub(super) sentbreak: bool,
    pub(super) abbr: bool,
    pub(super) ellipsis: bool,
}

pub(super) const NUMBER: &str = "##number##";

impl Token {
    fn new(text: String) -> Self {
        let lowered = text.to_lowercase();
        let kind = if is_number(&lowered) {
            NUMBER.to_owned()
        } else {
            lowered
        };
        Self {
            period_final: text.ends_with('.'),
            text,
            kind,
            sentbreak: false,
            abbr: false,
            ellipsis: false,
        }
    }

    /// The type without its final period (`type_no_period`).
    pub(super) fn kind_no_period(&self) -> &str {
        match self.kind.strip_suffix('.') {
            Some(stem) if !stem.is_empty() => stem,
            _ => &self.kind,
        }
    }

    /// The type without its final period if the token is a sentence break (`type_no_sentperiod`).
    pub(super) fn kind_no_sentperiod(&self) -> &str {
        if self.sentbreak {
            self.kind_no_period()
        } else {
            &self.kind
        }
    }

    pub(super) fn first_upper(&self) -> bool {
        self.text.chars().next().is_some_and(char::is_uppercase)
    }

    pub(super) fn first_lower(&self) -> bool {
        self.text.chars().next().is_some_and(char::is_lowercase)
    }

    /// Two or more periods and nothing else.
    pub(super) fn is_ellipsis(&self) -> bool {
        self.text.chars().count() >= 2 && self.text.chars().all(|c| c == '.')
    }

    /// One letter and a period (`[^\W\d]\.$`).
    pub(super) fn is_initial(&self) -> bool {
        let mut chars = self.text.chars();
        match (chars.next(), chars.next(), chars.next()) {
            (Some(letter), Some('.'), None) => is_word_non_digit(letter),
            _ => false,
        }
    }
}

/// `[^\W\d]`: a letter or an underscore.
fn is_word_non_digit(c: char) -> bool {
    c.is_alphabetic() || c == '_'
}

/// `\d`: a decimal digit of any script.
fn is_digit(c: char) -> bool {
    let cp = u32::from(c);
    let at = RUN_STARTS.partition_point(|&start| start <= cp);
    at > 0 && cp < RUN_STARTS[at - 1] + 10
}

/// `^-?[\.,]?\d[\d,\.-]*\.?$`: the token is a number.
fn is_number(s: &str) -> bool {
    let chars: Vec<char> = s.chars().collect();
    let mut i = usize::from(chars.first() == Some(&'-'));
    if matches!(chars.get(i), Some('.' | ',')) && chars.get(i + 1).is_some_and(|&c| is_digit(c)) {
        i += 1;
    }
    chars.get(i).is_some_and(|&c| is_digit(c))
        && chars[i + 1..]
            .iter()
            .all(|&c| is_digit(c) || matches!(c, ',' | '.' | '-'))
}

/// The tokens of `text`: split into lines, and each non-blank line into words and punctuation.
pub(super) fn tokenize_words(text: &[char]) -> Vec<Token> {
    text.split(|&c| c == '\n')
        .filter(|line| !py_strip(&line.iter().collect::<String>()).is_empty())
        .flat_map(word_tokenize)
        .map(Token::new)
        .collect()
}

/// `PunktLanguageVars.word_tokenize`: the regular expression's `findall` over one line.
fn word_tokenize(line: &[char]) -> Vec<String> {
    let mut tokens = Vec::new();
    let mut i = 0;
    while i < line.len() {
        match token_len(line, i) {
            Some(len) => {
                tokens.push(line[i..i + len].iter().collect());
                i += len;
            }
            None => i += 1,
        }
    }
    tokens
}

/// The length of the token starting at `i`, trying the three alternatives of the pattern in order:
/// a multi-character punctuation run; a word (lazy, up to the first place a word may end); any
/// single non-space character.
fn token_len(line: &[char], i: usize) -> Option<usize> {
    if let Some(len) = multi_char(line, i) {
        return Some(len);
    }
    let first = line[i];
    if first.is_whitespace() {
        return None;
    }
    if cannot_start_word(first) {
        return Some(1);
    }
    let mut end = i + 1;
    while !word_may_end_at(line, end) {
        end += 1;
    }
    Some(end - i)
}

/// The complement of `(?=WordStart)`: characters a word may not begin with.
fn cannot_start_word(c: char) -> bool {
    matches!(
        c,
        '(' | '"'
            | '`'
            | '{'
            | '['
            | ':'
            | ';'
            | '&'
            | '#'
            | '*'
            | '@'
            | ')'
            | '}'
            | ']'
            | '-'
            | ','
    )
}

/// `NonWord`: punctuation that ends a word wherever it stands. Includes the curly quotes and
/// guillemets of NLTK 3.10.
pub(super) fn is_non_word(c: char) -> bool {
    matches!(
        c,
        ')' | '"'
            | ';'
            | '}'
            | ']'
            | '*'
            | ':'
            | '@'
            | '\''
            | '('
            | '{'
            | '['
            | '\u{2018}'
            | '\u{2019}'
            | '\u{201c}'
            | '\u{201d}'
            | '\u{ab}'
            | '\u{bb}'
            | '?'
            | '!'
    )
}

/// The lookahead that ends a word: whitespace, the end, punctuation, a multi-character
/// punctuation run, or a comma that is itself followed by one of those.
fn word_may_end_at(line: &[char], j: usize) -> bool {
    let Some(&c) = line.get(j) else {
        return true;
    };
    c.is_whitespace()
        || is_non_word(c)
        || multi_char(line, j).is_some()
        || (c == ','
            && line.get(j + 1).is_none_or(|&n| {
                n.is_whitespace() || is_non_word(n) || multi_char(line, j + 1).is_some()
            }))
}

/// `MultiChar`: `-{2,}`, `.{2,}` or `(. ){2,}.` at `i`; the length of the match.
fn multi_char(line: &[char], i: usize) -> Option<usize> {
    let run = |c: char| line[i..].iter().take_while(|&&x| x == c).count();
    match line[i] {
        '-' => Some(run('-')).filter(|&n| n >= 2),
        '.' => {
            let dots = run('.');
            if dots >= 2 {
                return Some(dots);
            }
            spaced_dots(line, i)
        }
        _ => None,
    }
}

/// `(?:\.\s){2,}\.`: greedy pairs of a period and one space, then a period; gives back a pair
/// when the last one is not followed by a period.
fn spaced_dots(line: &[char], i: usize) -> Option<usize> {
    let mut pairs = 0;
    while line.get(i + 2 * pairs) == Some(&'.')
        && line
            .get(i + 2 * pairs + 1)
            .is_some_and(|c| c.is_whitespace())
    {
        pairs += 1;
    }
    if line.get(i + 2 * pairs) != Some(&'.') {
        pairs = pairs.checked_sub(1)?;
    }
    (pairs >= 2).then_some(2 * pairs + 1)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn words(s: &str) -> Vec<String> {
        word_tokenize(&s.chars().collect::<Vec<_>>())
    }

    #[test]
    fn punctuation_other_than_the_period_splits_off() {
        assert_eq!(
            words("Hi, (the) \"end.\""),
            ["Hi", ",", "(", "the", ")", "\"", "end.", "\""]
        );
        assert_eq!(words("a,b c;d"), ["a,b", "c", ";", "d"]);
    }

    #[test]
    fn multi_character_punctuation_is_one_token() {
        assert_eq!(
            words("wait... no -- yes"),
            ["wait", "...", "no", "--", "yes"]
        );
        assert_eq!(words("a . . . b"), ["a", ". . .", "b"]);
        assert_eq!(words("a . . b"), ["a", ".", ".", "b"]);
    }

    #[test]
    fn numbers_are_recognised_in_any_script() {
        for number in ["5", "-5", ".5", "1,000.50", "3.", "\u{661}\u{662}"] {
            assert!(is_number(number), "{number}");
        }
        for word in ["", "-", ".", "5a", "a5", "\u{bd}", "--5"] {
            assert!(!is_number(word), "{word}");
        }
    }

    #[test]
    fn initials_are_one_letter_and_a_period() {
        assert!(Token::new("J.".into()).is_initial());
        assert!(!Token::new("Jo.".into()).is_initial());
        assert!(!Token::new("5.".into()).is_initial());
    }

    #[test]
    fn the_type_drops_a_final_period_only_after_something() {
        assert_eq!(Token::new("Dr.".into()).kind_no_period(), "dr");
        assert_eq!(Token::new(".".into()).kind_no_period(), ".");
    }
}
