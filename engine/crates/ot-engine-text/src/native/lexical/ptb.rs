//! NLTK's `NLTKWordTokenizer` (the Penn Treebank rules `word_tokenize` applies to a sentence),
//! step for step: the regular expressions and their order are those of `nltk/tokenize/destructive.py`
//! (NLTK 3.10.4), written for `fancy-regex` because they use look-around.
//!
//! Python's `re` and this crate differ in three places, handled here so the output is the same:
//! `$` (Python's also matches before a final newline), `\s` (Python's includes the four
//! separator controls U+001C to U+001F) and the possessive quantifier of the first punctuation
//! rule (an atomic group). Docs: <https://docs.rs/fancy-regex/0.21.0/fancy_regex/> and
//! `fancy-regex/fancy-regex/docs/syntax.md`.

use fancy_regex::Regex;

/// Python's `\s`: Unicode white space and the separator controls U+001C to U+001F.
const S: &str = r"[\s\x1c-\x1f]";
/// Python's `$` without `MULTILINE`: the end, or just before a final newline.
const END: &str = r"(?=\n?\z)";

/// A rule: pattern and replacement (`${n}` groups).
type Rule = (&'static str, &'static str);

const STARTING_QUOTES: &[Rule] = &[
    ("([«“‘„]|[`]+)", " ${1} "),
    (r#"^""#, "``"),
    ("(``)", " ${1} "),
    (r#"([ \(\[{<])("|'{2})"#, "${1} `` "),
    (r"(?i)(?<!\w)(')(?!(?:re|ve|ll|m|t|s|d|n)\b)(?=\w)", "${1} "),
];

const ENDING_QUOTES: &[Rule] = &[
    ("([»”’])", " ${1} "),
    ("''", " '' "),
    (r#"""#, " '' "),
    (r"\s+", " "),
    (r"([^' ])('[sS]|'[mM]|'[dD]|') ", "${1} ${2} "),
    (r"([^' ])('ll|'LL|'re|'RE|'ve|'VE|n't|N'T) ", "${1} ${2} "),
];

const CONTRACTIONS: &[Rule] = &[
    (r"(?i)\b(can)(not)\b", " ${1} ${2} "),
    (r"(?i)\b(d)('ye)\b", " ${1} ${2} "),
    (r"(?i)\b(gim)(me)\b", " ${1} ${2} "),
    (r"(?i)\b(gon)(na)\b", " ${1} ${2} "),
    (r"(?i)\b(got)(ta)\b", " ${1} ${2} "),
    (r"(?i)\b(lem)(me)\b", " ${1} ${2} "),
    (r"(?i)\b(more)('n)\b", " ${1} ${2} "),
    (r"(?i)\b(wan)(na)(?=\s)", " ${1} ${2} "),
    (r"(?i) ('t)(is)\b", " ${1} ${2} "),
    (r"(?i) ('t)(was)\b", " ${1} ${2} "),
];

/// The compiled rules.
#[derive(Debug)]
pub struct Treebank {
    starting: Vec<(Regex, &'static str)>,
    punctuation: Vec<(Regex, String)>,
    parens: Regex,
    dashes: Regex,
    ending: Vec<(Regex, &'static str)>,
    contractions: Vec<(Regex, &'static str)>,
}

fn compile(rules: &[Rule]) -> Result<Vec<(Regex, &'static str)>, fancy_regex::Error> {
    rules
        .iter()
        .map(|(pattern, rep)| Ok((Regex::new(pattern)?, *rep)))
        .collect()
}

fn apply(
    rules: &[(Regex, impl AsRef<str>)],
    mut text: String,
) -> Result<String, fancy_regex::Error> {
    for (re, rep) in rules {
        text = re.try_replacen(&text, 0, rep.as_ref())?.into_owned();
    }
    Ok(text)
}

impl Treebank {
    /// Compiles the rules.
    ///
    /// # Errors
    ///
    /// A rule that does not compile (a defect of this file, caught by every test).
    pub fn new() -> Result<Self, fancy_regex::Error> {
        let closers = r#"\]\)}>"'"#;
        let punctuation: Vec<(String, &'static str)> = vec![
            // The class holds a space right before `\s*$`; possessive, as in NLTK.
            (
                format!(r#"([^\.])(\.)((?>[{closers}»”’ ]*)){S}*\z"#),
                "${1} ${2} ${3} ",
            ),
            (r"([:,])([^\d])".into(), " ${1} ${2}"),
            (format!("([:,]){END}"), " ${1} "),
            (r"\.{2,}".into(), " ${0} "),
            (r"[;@#$%&]".into(), " ${0} "),
            (r"[\u{2012}-\u{2015}]".into(), " ${0} "),
            (
                format!(r#"([^\.])(\.)([{closers}]*){S}*\z"#),
                "${1} ${2}${3} ",
            ),
            (r"[?!]".into(), " ${0} "),
            (r"([^'])' ".into(), "${1} ' "),
            (r"[*]".into(), " ${0} "),
        ];
        Ok(Self {
            starting: compile(STARTING_QUOTES)?,
            punctuation: punctuation
                .into_iter()
                .map(|(p, rep)| Ok((Regex::new(&p)?, rep.to_owned())))
                .collect::<Result<_, fancy_regex::Error>>()?,
            parens: Regex::new(r"[\]\[\(\)\{\}\<\>]")?,
            dashes: Regex::new("--")?,
            ending: compile(ENDING_QUOTES)?,
            contractions: compile(CONTRACTIONS)?,
        })
    }

    /// The tokens of one sentence: `NLTKWordTokenizer().tokenize(text)`.
    ///
    /// # Errors
    ///
    /// The regex engine's backtrack limit, for a pathological text.
    pub fn tokens(&self, text: &str) -> Result<Vec<String>, fancy_regex::Error> {
        let mut text = apply(&self.starting, text.to_owned())?;
        text = apply(&self.punctuation, text)?;
        text = self.parens.try_replacen(&text, 0, " ${0} ")?.into_owned();
        text = self.dashes.try_replacen(&text, 0, " -- ")?.into_owned();
        text = format!(" {text} ");
        text = apply(&self.ending, text)?;
        text = apply(&self.contractions, text)?;
        Ok(text
            .split(|c: char| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c))
            .filter(|t| !t.is_empty())
            .map(str::to_owned)
            .collect())
    }
}
