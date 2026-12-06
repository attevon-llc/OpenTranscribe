//! `cargo xtask licences [--check]`: the third-party licence inventory.
//!
//! Runs cargo-about (<https://embarkstudios.github.io/cargo-about/>) with `about.toml` and
//! `about.hbs` and writes `THIRD_PARTY_LICENSES.md`. With `--check` it writes nothing and fails
//! when the committed file is out of date, so CI catches a dependency change that forgot it.

use std::path::{Path, PathBuf};
use std::process::Command;

/// The cargo-about invocation. Every package of the workspace, each with ALL its features: an
/// image may be built with any feature set (`kernels`, `cuda`, `gender`, ...) and must ship
/// the licence of every crate it links, so the inventory is the union over all of them, the
/// same graph `deny.toml` checks (`all-features = true`). AGPL-3.0 and Apache-2.0 distribution
/// both require it.
const ABOUT_ARGS: &[&str] = &[
    "about",
    "generate",
    "--locked",
    "--workspace",
    "--all-features",
    "about.hbs",
];

/// The generated inventory, relative to the engine workspace root.
const OUTPUT: &str = "THIRD_PARTY_LICENSES.md";

/// What can go wrong while generating or checking the inventory.
#[derive(Debug, thiserror::Error)]
pub(crate) enum LicencesError {
    /// cargo-about could not be started (usually: not installed).
    #[error(
        "cannot run `cargo about` (install it with `cargo install cargo-about --locked --features cli`): {0}"
    )]
    Spawn(#[source] std::io::Error),
    /// cargo-about ran and failed.
    #[error("`cargo about generate` failed: {0}")]
    Generate(String),
    /// The inventory file could not be read or written.
    #[error("cannot access {path}: {source}")]
    File {
        /// The file involved.
        path: PathBuf,
        /// The underlying error.
        #[source]
        source: std::io::Error,
    },
    /// `--check` found a stale inventory.
    #[error("{OUTPUT} is out of date: run `cargo xtask licences` and commit the result")]
    Stale,
}

/// Generates the inventory under `root`, or checks that the committed one is current.
///
/// # Errors
///
/// Returns a [`LicencesError`] when cargo-about is missing or fails, the file cannot be
/// accessed, or (with `check`) the committed file differs from a fresh run.
pub(crate) fn run(root: &Path, check: bool) -> Result<(), LicencesError> {
    let output = Command::new("cargo")
        .args(ABOUT_ARGS)
        .current_dir(root)
        .output()
        .map_err(LicencesError::Spawn)?;
    if !output.status.success() {
        return Err(LicencesError::Generate(
            String::from_utf8_lossy(&output.stderr).into_owned(),
        ));
    }
    let generated = normalise(&output.stdout);
    let target = root.join(OUTPUT);
    if check {
        let committed = std::fs::read(&target).map_err(|source| LicencesError::File {
            path: target.clone(),
            source,
        })?;
        return if committed == generated.as_bytes() {
            Ok(())
        } else {
            Err(LicencesError::Stale)
        };
    }
    std::fs::write(&target, generated).map_err(|source| LicencesError::File {
        path: target,
        source,
    })
}

/// LF line endings and one trailing newline, as the repository's mixed-line-ending and
/// end-of-file hooks leave every text file; without this the hooks would rewrite the generated
/// file (some crates ship CRLF licence texts) and `--check` would then fail.
fn normalise(raw: &[u8]) -> String {
    let mut text = String::from_utf8_lossy(raw)
        .replace("\r\n", "\n")
        .trim_end()
        .to_owned();
    text.push('\n');
    text
}

#[cfg(test)]
mod tests {
    use super::normalise;

    #[test]
    fn output_ends_with_exactly_one_newline() {
        assert_eq!(normalise(b"a\n\n\n"), "a\n");
        assert_eq!(normalise(b"a"), "a\n");
    }

    #[test]
    fn the_inventory_covers_every_feature_an_image_can_enable() {
        assert!(super::ABOUT_ARGS.contains(&"--all-features"));
        assert!(super::ABOUT_ARGS.contains(&"--workspace"));
    }

    #[test]
    fn crlf_licence_texts_become_lf() {
        assert_eq!(normalise(b"MIT\r\n\r\ntext\r\n"), "MIT\n\ntext\n");
    }
}
