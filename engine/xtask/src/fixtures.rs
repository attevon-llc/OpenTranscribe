//! `cargo xtask fixtures check|tighten [--engine-dir <dir>]`: the size ratchet of the binary
//! files committed under `engine/`.
//!
//! Every clone pays for a committed binary for ever, so their total may not exceed the number in
//! `engine/xtask/fixtures-budget.txt`, and that number only goes down: `check` fails on a total
//! above the budget (shrink or drop the fixture, or generate it in the test) and on a total
//! below it (run `tighten`, which lowers the number and never raises it). A file counts when git
//! tracks it and stores it as binary (`git ls-files --eol` reports `i/-text`: a NUL byte in its
//! first 8000 bytes, or a `binary` attribute); its size is the one on disk.

use std::path::{Path, PathBuf};
use std::process::Command;

/// The budget file, relative to the engine workspace root.
const BUDGET: &str = "xtask/fixtures-budget.txt";

/// A parsed `fixtures` command line.
#[derive(Debug, PartialEq, Eq)]
pub(crate) struct Request {
    /// Lower the budget to the total instead of comparing.
    pub tighten: bool,
    /// The engine workspace root; `None` is the one this xtask was built from.
    pub engine: Option<PathBuf>,
}

/// What can stop the check.
#[derive(Debug, thiserror::Error)]
pub(crate) enum FixturesError {
    /// A file could not be read or written.
    #[error("{what} {path}: {source}")]
    Io {
        /// The step.
        what: &'static str,
        /// The file.
        path: PathBuf,
        /// The cause.
        #[source]
        source: std::io::Error,
    },
    /// `git ls-files` did not run or failed.
    #[error("git ls-files --eol failed in {0}: {1}")]
    Git(PathBuf, String),
    /// The budget file holds no number.
    #[error("{0} holds no byte count (one integer line; `#` lines are comments)")]
    NoBudget(PathBuf),
    /// The committed binaries outgrew the budget.
    #[error(
        "committed binaries under engine/ total {total} bytes, over the budget of {budget} \
         ({BUDGET}) by {}. The largest:\n{largest}\nShrink or drop a fixture, or generate it in \
         the test; the budget only goes down.",
        total - budget
    )]
    Over {
        /// Bytes on disk.
        total: u64,
        /// Bytes allowed.
        budget: u64,
        /// The largest files, one per line.
        largest: String,
    },
    /// The budget is higher than the total: the ratchet was not tightened.
    #[error(
        "committed binaries under engine/ total {total} bytes, under the budget of {budget}: \
         run `cargo xtask fixtures tighten` and commit {BUDGET}"
    )]
    Stale {
        /// Bytes on disk.
        total: u64,
        /// Bytes allowed.
        budget: u64,
    },
    /// `tighten` was asked to raise the budget.
    #[error("the total ({total}) is over the budget ({budget}); tighten never raises it")]
    WouldRaise {
        /// Bytes on disk.
        total: u64,
        /// Bytes allowed.
        budget: u64,
    },
}

/// Parses the arguments after `fixtures`.
pub(crate) fn parse(args: &[&str]) -> Result<Request, String> {
    let (tighten, rest) = match args {
        ["check", rest @ ..] => (false, rest),
        ["tighten", rest @ ..] => (true, rest),
        other => return Err(format!("unknown fixtures arguments {other:?}")),
    };
    let engine = match rest {
        [] => None,
        ["--engine-dir", dir] => Some(PathBuf::from(dir)),
        other => return Err(format!("unknown fixtures arguments {other:?}")),
    };
    Ok(Request { tighten, engine })
}

fn io(what: &'static str, path: &Path) -> impl FnOnce(std::io::Error) -> FixturesError {
    let path = path.to_path_buf();
    move |source| FixturesError::Io { what, path, source }
}

/// The tracked binary files under `engine` with their sizes on disk, largest first.
fn binaries(engine: &Path) -> Result<Vec<(u64, String)>, FixturesError> {
    let out = Command::new("git")
        .args(["ls-files", "--eol", "-z", "--", "."])
        .current_dir(engine)
        .output()
        .map_err(|error| FixturesError::Git(engine.to_path_buf(), error.to_string()))?;
    if !out.status.success() {
        let stderr = String::from_utf8_lossy(&out.stderr).trim().to_owned();
        return Err(FixturesError::Git(engine.to_path_buf(), stderr));
    }
    let listing = String::from_utf8_lossy(&out.stdout);
    let mut files = Vec::new();
    for record in listing.split('\0') {
        let Some((info, path)) = record.split_once('\t') else {
            continue;
        };
        if !info.starts_with("i/-text") {
            continue;
        }
        // A tracked file deleted from the working tree is on its way out of the index.
        if let Ok(meta) = std::fs::metadata(engine.join(path)) {
            files.push((meta.len(), path.to_owned()));
        }
    }
    files.sort_by(|a, b| b.cmp(a));
    Ok(files)
}

fn read_budget(path: &Path) -> Result<u64, FixturesError> {
    let text = std::fs::read_to_string(path).map_err(io("cannot read", path))?;
    text.lines()
        .map(str::trim)
        .find(|line| !line.is_empty() && !line.starts_with('#'))
        .and_then(|line| line.parse().ok())
        .ok_or_else(|| FixturesError::NoBudget(path.to_path_buf()))
}

/// Runs the request; `workspace` is the default engine root. Returns the line to print.
///
/// # Errors
///
/// See [`FixturesError`].
pub(crate) fn run(request: &Request, workspace: &Path) -> Result<String, FixturesError> {
    let engine = request.engine.as_deref().unwrap_or(workspace);
    let budget_path = engine.join(BUDGET);
    let budget = read_budget(&budget_path)?;
    let files = binaries(engine)?;
    let total: u64 = files.iter().map(|(size, _)| size).sum();
    if request.tighten {
        if total > budget {
            return Err(FixturesError::WouldRaise { total, budget });
        }
        let text =
            std::fs::read_to_string(&budget_path).map_err(io("cannot read", &budget_path))?;
        let comments: String = text
            .lines()
            .filter(|line| line.trim_start().starts_with('#'))
            .map(|line| format!("{line}\n"))
            .collect();
        std::fs::write(&budget_path, format!("{comments}{total}\n"))
            .map_err(io("cannot write", &budget_path))?;
        return Ok(format!("fixtures budget: {budget} -> {total} bytes"));
    }
    match total.cmp(&budget) {
        std::cmp::Ordering::Greater => Err(FixturesError::Over {
            total,
            budget,
            largest: files
                .iter()
                .take(10)
                .map(|(size, path)| format!("  {size:>10}  {path}"))
                .collect::<Vec<_>>()
                .join("\n"),
        }),
        std::cmp::Ordering::Less => Err(FixturesError::Stale { total, budget }),
        std::cmp::Ordering::Equal => Ok(format!(
            "fixtures: {} committed binaries, {total} bytes, at the budget",
            files.len()
        )),
    }
}

#[cfg(test)]
mod tests {
    use std::path::PathBuf;

    use super::{Request, parse};

    #[test]
    fn check_and_tighten_parse_with_an_engine_dir() {
        assert_eq!(
            parse(&["check"]),
            Ok(Request {
                tighten: false,
                engine: None
            })
        );
        assert_eq!(
            parse(&["tighten", "--engine-dir", "e"]),
            Ok(Request {
                tighten: true,
                engine: Some(PathBuf::from("e"))
            })
        );
        assert!(parse(&[]).is_err());
        assert!(parse(&["check", "--force"]).is_err());
    }
}
