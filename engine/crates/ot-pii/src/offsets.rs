//! Byte offsets (what Rust's regex engines return) to code-point offsets (what Python returns).

/// The code-point index of every byte offset of one text that starts a character.
#[derive(Debug)]
pub(crate) struct Offsets {
    /// `cp[i]` for each byte `i` on a character boundary, plus the end of the text.
    cp: Vec<usize>,
    ascii: bool,
}

impl Offsets {
    pub(crate) fn new(text: &str) -> Self {
        if text.is_ascii() {
            return Self {
                cp: Vec::new(),
                ascii: true,
            };
        }
        let mut cp = vec![0; text.len() + 1];
        let mut n = 0;
        for (byte, ch) in text.char_indices() {
            for slot in cp.iter_mut().skip(byte).take(ch.len_utf8()) {
                *slot = n;
            }
            n += 1;
        }
        if let Some(last) = cp.last_mut() {
            *last = n;
        }
        Self { cp, ascii: false }
    }

    /// The code-point offset of byte offset `byte` (which lies on a character boundary).
    pub(crate) fn cp(&self, byte: usize) -> usize {
        if self.ascii {
            byte
        } else {
            self.cp.get(byte).copied().unwrap_or(byte)
        }
    }
}

/// The number of code points in `s` (Python `len`).
pub(crate) fn cp_len(s: &str) -> usize {
    s.chars().count()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn maps_bytes_to_code_points() {
        let text = "aé€😀b";
        let o = Offsets::new(text);
        let starts: Vec<usize> = text.char_indices().map(|(b, _)| o.cp(b)).collect();
        assert_eq!(starts, vec![0, 1, 2, 3, 4]);
        assert_eq!(o.cp(text.len()), 5);
        assert_eq!(Offsets::new("abc").cp(2), 2);
        assert_eq!(cp_len(text), 5);
    }
}
