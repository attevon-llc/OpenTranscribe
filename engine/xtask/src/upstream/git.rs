//! The `git` plumbing the pin checker runs: one function per question it asks.
//!
//! Everything shells out to the `git` binary (the Pro Git book, "Git Internals"): `rev-parse`
//! for hashes, `read-tree` plus `apply --cached` plus `write-tree` to replay patches without a
//! working tree, `patch-id --stable` to compare a commit with a patch file. Nothing here writes
//! to a repository it was only asked to read: replays happen in a scratch clone.

use std::io::Write as _;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicU32, Ordering};

/// A failed `git` call.
#[derive(Debug, thiserror::Error)]
pub(super) enum GitError {
    /// `git` could not be started.
    #[error("cannot run git: {0}")]
    Spawn(#[source] std::io::Error),
    /// `git` ran and exited non-zero.
    #[error("`git {args}` failed: {stderr}")]
    Failed {
        /// The arguments, space-joined.
        args: String,
        /// What git printed on stderr.
        stderr: String,
    },
    /// A scratch directory could not be made.
    #[error("cannot create a scratch directory: {0}")]
    Scratch(#[source] std::io::Error),
}

/// Runs `git <args>` in `dir`, feeding `stdin` if given; returns trimmed stdout.
///
/// # Errors
///
/// [`GitError`] when git cannot start or exits non-zero.
pub(super) fn git(
    dir: &Path,
    args: &[&str],
    envs: &[(&str, &Path)],
    stdin: Option<&[u8]>,
) -> Result<String, GitError> {
    let mut command = Command::new("git");
    command
        .args(args)
        .current_dir(dir)
        .stdin(if stdin.is_some() {
            Stdio::piped()
        } else {
            Stdio::null()
        })
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    for (key, value) in envs {
        command.env(key, value);
    }
    let mut child = command.spawn().map_err(GitError::Spawn)?;
    if let (Some(bytes), Some(mut pipe)) = (stdin, child.stdin.take()) {
        pipe.write_all(bytes).map_err(GitError::Spawn)?;
    }
    let output = child.wait_with_output().map_err(GitError::Spawn)?;
    if output.status.success() {
        Ok(String::from_utf8_lossy(&output.stdout).trim().to_owned())
    } else {
        Err(GitError::Failed {
            args: args.join(" "),
            stderr: String::from_utf8_lossy(&output.stderr).trim().to_owned(),
        })
    }
}

/// A scratch directory removed when dropped.
pub(super) struct Scratch(PathBuf);

impl Scratch {
    /// Creates a fresh, empty directory in the system temp dir.
    ///
    /// # Errors
    ///
    /// [`GitError::Scratch`] when it cannot be created.
    pub(super) fn new() -> Result<Self, GitError> {
        static NEXT: AtomicU32 = AtomicU32::new(0);
        let path = std::env::temp_dir().join(format!(
            "ot-upstream-check-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        std::fs::create_dir_all(&path).map_err(GitError::Scratch)?;
        Ok(Self(path))
    }

    /// The directory.
    #[must_use]
    pub(super) fn path(&self) -> &Path {
        &self.0
    }
}

impl Drop for Scratch {
    fn drop(&mut self) {
        // Best effort: a leftover temp directory is harmless, and Drop cannot report.
        drop(std::fs::remove_dir_all(&self.0));
    }
}

/// Clones `source` (a path or URL) into `scratch` without a checkout, then returns the tree
/// hash of `commit` with `patches` applied in order. `shallow` clones one tag deep (for URLs).
///
/// # Errors
///
/// [`GitError`] when the clone, the commit lookup or a patch fails; a patch that does not apply
/// cleanly is an error naming the file.
pub(super) fn replay(
    scratch: &Scratch,
    source: &str,
    tag: &str,
    commit: &str,
    patches: &[PathBuf],
) -> Result<String, GitError> {
    let shallow = source.contains("://");
    let mut args = vec!["clone", "--quiet", "--no-checkout"];
    if shallow {
        args.extend(["--depth", "1", "--branch", tag]);
    }
    args.extend([source, "repo"]);
    git(scratch.path(), &args, &[], None)?;
    let repo = scratch.path().join("repo");
    let resolved = git(
        &repo,
        &["rev-parse", &format!("{tag}^{{commit}}")],
        &[],
        None,
    )?;
    if resolved != commit {
        return Err(GitError::Failed {
            args: format!("rev-parse {tag}"),
            stderr: format!("tag {tag} is {resolved}, the ledger says {commit}"),
        });
    }
    let index = scratch.path().join("index");
    let envs = [("GIT_INDEX_FILE", index.as_path())];
    git(&repo, &["read-tree", commit], &envs, None)?;
    for patch in patches {
        let file = patch.to_string_lossy();
        git(&repo, &["apply", "--cached", "--", &file], &envs, None)?;
    }
    git(&repo, &["write-tree"], &envs, None)
}
