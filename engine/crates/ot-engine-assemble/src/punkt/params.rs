//! The Punkt model files and their parser.

use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};

/// Why the model could not be loaded.
#[derive(Debug, thiserror::Error)]
pub enum PunktError {
    /// A model file could not be read.
    #[error("cannot read the Punkt model file {path}: {source}")]
    Read {
        /// The file.
        path: PathBuf,
        /// The cause.
        source: std::io::Error,
    },
    /// A line of a model file is not in the expected shape.
    #[error("{path} line {line}: {reason}")]
    Malformed {
        /// The file.
        path: PathBuf,
        /// One-based line number.
        line: usize,
        /// What is wrong.
        reason: &'static str,
    },
}

/// The learned parameters of a Punkt model (`PunktParameters`).
#[derive(Debug, Clone, Default)]
pub(crate) struct PunktParams {
    /// Word types known to be abbreviations (no trailing period).
    pub abbrev_types: HashSet<String>,
    /// Pairs (word before the period, word after) that are common collocations.
    pub collocations: HashSet<(String, String)>,
    /// Word types that often start sentences.
    pub sent_starters: HashSet<String>,
    /// Orthographic-context flags per word type.
    pub ortho_context: HashMap<String, u32>,
}

impl PunktParams {
    /// Reads `abbrev_types.txt`, `collocations.tab`, `sent_starters.txt` and `ortho_context.tab`
    /// from `dir`, as `nltk.tokenize.punkt.load_punkt_params` does.
    ///
    /// # Errors
    ///
    /// A file is missing, unreadable or malformed.
    pub(crate) fn from_dir(dir: &Path) -> Result<Self, PunktError> {
        let lines = |name: &str| -> Result<(PathBuf, Vec<String>), PunktError> {
            let path = dir.join(name);
            let text = std::fs::read_to_string(&path).map_err(|source| PunktError::Read {
                path: path.clone(),
                source,
            })?;
            Ok((path, text_lines(&text)))
        };
        let (path, collocations) = lines("collocations.tab")?;
        let collocations = collocations
            .iter()
            .enumerate()
            .map(
                |(i, line)| match line.split('\t').collect::<Vec<_>>().as_slice() {
                    [a, b] => Ok(((*a).to_owned(), (*b).to_owned())),
                    _ => Err(malformed(&path, i, "expected two tab-separated words")),
                },
            )
            .collect::<Result<_, _>>()?;
        let (path, ortho) = lines("ortho_context.tab")?;
        let ortho_context = ortho
            .iter()
            .enumerate()
            .map(|(i, line)| {
                let (word, flags) = line
                    .split_once('\t')
                    .ok_or_else(|| malformed(&path, i, "expected word and flags"))?;
                let flags = flags
                    .parse()
                    .map_err(|_| malformed(&path, i, "flags are not an integer"))?;
                Ok((word.to_owned(), flags))
            })
            .collect::<Result<_, PunktError>>()?;
        Ok(Self {
            abbrev_types: lines("abbrev_types.txt")?.1.into_iter().collect(),
            collocations,
            sent_starters: lines("sent_starters.txt")?.1.into_iter().collect(),
            ortho_context,
        })
    }
}

fn malformed(path: &Path, index: usize, reason: &'static str) -> PunktError {
    PunktError::Malformed {
        path: path.to_owned(),
        line: index + 1,
        reason,
    }
}

/// The lines of a text file as Python's text mode reads them: `\r\n` and a lone `\r` end a line
/// as `\n` does, and a final line terminator does not start another line.
fn text_lines(text: &str) -> Vec<String> {
    let unified = text.replace("\r\n", "\n").replace('\r', "\n");
    let mut lines: Vec<String> = unified.split('\n').map(str::to_owned).collect();
    if lines.last().is_some_and(String::is_empty) {
        lines.pop();
    }
    lines
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lines_follow_universal_newlines() {
        assert_eq!(text_lines("a\r\nb\rc\n"), ["a", "b", "c"]);
        assert_eq!(text_lines("a\n\nb"), ["a", "", "b"]);
        assert!(text_lines("").is_empty());
    }
}
