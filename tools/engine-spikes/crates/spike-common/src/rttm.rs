//! Reading RTTM. Writing RTTM is left to `speakrs::DiarizationResult::rttm`, which is the
//! format under test.

use crate::error::{Result, SpikeError};

/// One RTTM `SPEAKER` line.
#[derive(Debug, Clone, PartialEq)]
pub struct Turn {
    /// Start in seconds.
    pub start: f64,
    /// End in seconds.
    pub end: f64,
    /// Speaker label.
    pub speaker: String,
}

impl Turn {
    /// Length in seconds.
    #[must_use]
    pub fn duration(&self) -> f64 {
        self.end - self.start
    }
}

/// Parse RTTM text. Only `SPEAKER` lines are read; blank lines and `;;` comments are skipped.
///
/// # Errors
///
/// Returns [`SpikeError::Invalid`] naming the line number when a `SPEAKER` line is malformed.
pub fn parse(text: &str) -> Result<Vec<Turn>> {
    let mut turns = Vec::new();
    for (number, line) in text.lines().enumerate() {
        let fields: Vec<&str> = line.split_whitespace().collect();
        if fields.first() != Some(&"SPEAKER") {
            continue;
        }
        let bad = |what: &str| SpikeError::Invalid(format!("rttm line {}: {what}", number + 1));
        let (Some(start), Some(duration), Some(speaker)) = (
            fields.get(3).and_then(|v| v.parse::<f64>().ok()),
            fields.get(4).and_then(|v| v.parse::<f64>().ok()),
            fields.get(7),
        ) else {
            return Err(bad(
                "expected `SPEAKER file chan start dur <NA> <NA> speaker ...`",
            ));
        };
        if duration < 0.0 {
            return Err(bad("negative duration"));
        }
        turns.push(Turn {
            start,
            end: start + duration,
            speaker: (*speaker).to_owned(),
        });
    }
    Ok(turns)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_speaker_lines_and_skips_the_rest() {
        let text = ";; comment\nSPEAKER ES2004a 1 1.250 3.500 <NA> <NA> FEE005 <NA> <NA>\n\n\
                    SPEAKER ES2004a 1 5.000 0.750 <NA> <NA> MEE006 <NA> <NA>\n";
        let turns = parse(text).unwrap();
        assert_eq!(turns.len(), 2);
        assert_eq!(turns[0].speaker, "FEE005");
        assert!((turns[0].end - 4.75).abs() < 1e-9);
        assert!((turns[1].duration() - 0.75).abs() < 1e-9);
    }

    #[test]
    fn a_malformed_line_names_its_line_number() {
        let error = parse("SPEAKER f 1 abc 2.0 <NA> <NA> S <NA> <NA>").unwrap_err();
        assert!(error.to_string().contains("line 1"));
    }
}
