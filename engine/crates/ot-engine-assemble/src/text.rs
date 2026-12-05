//! String helpers that behave like the Python built-ins the ported code calls, so word and
//! character counts, trimming and case folding give the same results on the same text.

/// Python's `str.isspace` for one character: Unicode White_Space plus the four ASCII separator
/// controls U+001C to U+001F that Python also counts as whitespace.
pub(crate) fn is_py_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

/// Python's `str.strip()` with no argument.
pub(crate) fn py_strip(s: &str) -> &str {
    s.trim_matches(is_py_space)
}

/// Python's `str.split()` with no argument: runs of whitespace separate, empty parts are dropped.
pub(crate) fn py_split_whitespace(s: &str) -> impl Iterator<Item = &str> {
    s.split(is_py_space).filter(|part| !part.is_empty())
}

/// Python's `len(s)`: the number of code points, not bytes.
pub(crate) fn py_len(s: &str) -> usize {
    s.chars().count()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn strip_and_split_treat_the_ascii_separators_as_whitespace() {
        assert_eq!(py_strip("\u{1f} a b \u{a0}\n"), "a b");
        assert_eq!(
            py_split_whitespace("a\u{1c}b  c").collect::<Vec<_>>(),
            ["a", "b", "c"]
        );
    }

    #[test]
    fn len_counts_code_points() {
        assert_eq!(py_len("café"), 4);
        assert_eq!("café".len(), 5);
    }
}
