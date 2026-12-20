//! The Penn Treebank rules (`Treebank::tokens`, NLTK's `NLTKWordTokenizer`) on inline cases, so the
//! default tier reaches them: the NLTK goldens in `lexical_goldens.rs` are ignored without
//! `punkt_tab`. Expected tokens are what `NLTKWordTokenizer().tokenize` returns.

#![expect(
    clippy::unwrap_used,
    reason = "test helpers; a failed unwrap is a failed test"
)]

use ot_engine_text::native::lexical::Treebank;

fn tokens(text: &str) -> Vec<String> {
    Treebank::new().unwrap().tokens(text).unwrap()
}

fn check(text: &str, want: &[&str]) {
    assert_eq!(tokens(text), want, "{text:?}");
}

#[test]
fn contractions_split_the_clitic_off() {
    check("I can't go.", &["I", "ca", "n't", "go", "."]);
    check(
        "It's fine, they'll see.",
        &["It", "'s", "fine", ",", "they", "'ll", "see", "."],
    );
    check(
        "We've said we're done.",
        &["We", "'ve", "said", "we", "'re", "done", "."],
    );
}

#[test]
fn special_contractions_are_split_in_two() {
    check("I cannot", &["I", "can", "not"]);
    check(
        "gonna gotta wanna",
        &["gon", "na", "got", "ta", "wan", "na"],
    );
    check("gimme lemme", &["gim", "me", "lem", "me"]);
}

#[test]
fn double_quotes_become_latex_style_pairs() {
    check(
        "They said \"hello\" today",
        &["They", "said", "``", "hello", "''", "today"],
    );
    check("\"Hi\" he said", &["``", "Hi", "''", "he", "said"]);
}

#[test]
fn punctuation_is_separated_and_the_final_period_is_split() {
    check("Hello, world!", &["Hello", ",", "world", "!"]);
    check("Wait... what?", &["Wait", "...", "what", "?"]);
    check("done.", &["done", "."]);
    check("a;b", &["a", ";", "b"]);
}

#[test]
fn a_comma_inside_a_number_stays_attached() {
    check("pay 3,000 now", &["pay", "3,000", "now"]);
}

#[test]
fn brackets_and_dashes_are_their_own_tokens() {
    check("(x) [y]", &["(", "x", ")", "[", "y", "]"]);
    check("a--b", &["a", "--", "b"]);
}

#[test]
fn empty_and_blank_text_give_no_tokens() {
    check("", &[]);
    check("   \t ", &[]);
}
