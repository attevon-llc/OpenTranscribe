//! `cargo xtask upstream check [--offline] [--local] [--online]`: the pin checker, and
//! `cargo xtask upstream vendor` ([`vendor()`]), the patched sources the engine image builds.
//!
//! The offline checks always run (see [`ledger`]). `--local` adds the proof for patched local
//! clones; `--online` replays the patches onto a fresh checkout of each upstream tag, which is
//! what CI can do because it cannot see the clones. See `engine/upstream/UPSTREAM_PRS.md`.

mod git;
mod ledger;
mod vendor;

use std::path::{Path, PathBuf};

use git::{GitError, Scratch, git, replay};
use ledger::{CrateEntry, Layout, Ledger, offline_problems};

/// Which checks beyond the offline ones to run.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct Modes {
    /// Prove each local clone's branch is the tag plus the listed patches.
    pub local: bool,
    /// Apply the patches to a fresh checkout of each upstream tag.
    pub online: bool,
}

/// What can stop the checker.
#[derive(Debug, thiserror::Error)]
pub(crate) enum UpstreamError {
    /// `pins.toml` could not be read.
    #[error("cannot read {path}: {source}")]
    Read {
        /// The file.
        path: PathBuf,
        /// The cause.
        #[source]
        source: std::io::Error,
    },
    /// `pins.toml` is not valid for the schema.
    #[error("pins.toml: {0}")]
    Parse(#[from] toml::de::Error),
    /// The checks ran and found problems.
    #[error("{} problem(s):\n  {}", .0.len(), .0.join("\n  "))]
    Problems(Vec<String>),
}

/// Runs the checks under the engine workspace root `engine`.
///
/// # Errors
///
/// [`UpstreamError::Problems`] lists everything wrong; read and parse errors stop early.
pub(crate) fn run(engine: &Path, modes: Modes) -> Result<(), UpstreamError> {
    let (layout, ledger) = read(engine)?;
    let mut problems = offline_problems(&ledger, &layout);
    if problems.is_empty() {
        for entry in &ledger.crates {
            problems.extend(replay_problems(entry, &layout, modes));
        }
    }
    if problems.is_empty() {
        Ok(())
    } else {
        Err(UpstreamError::Problems(problems))
    }
}

/// Writes the patched source of every ledger crate with patches to `<out>/<crate>`, from the
/// crates.io packages Cargo extracted under `registry_src` (see [`vendor::vendor`]); returns
/// the crates written.
///
/// # Errors
///
/// The ledger cannot be read, or [`UpstreamError::Problems`] naming why a crate was refused.
pub(crate) fn vendor(
    engine: &Path,
    registry_src: &Path,
    out: &Path,
) -> Result<Vec<String>, UpstreamError> {
    let (layout, ledger) = read(engine)?;
    vendor::vendor(&ledger, &layout, registry_src, out)
}

/// The layout under `engine` (made absolute: git runs in other directories) and its ledger.
fn read(engine: &Path) -> Result<(Layout, Ledger), UpstreamError> {
    let engine = std::fs::canonicalize(engine).map_err(|source| UpstreamError::Read {
        path: engine.to_path_buf(),
        source,
    })?;
    let layout = Layout::new(&engine);
    let path = layout.upstream.join("pins.toml");
    let text = std::fs::read_to_string(&path).map_err(|source| UpstreamError::Read {
        path: path.clone(),
        source,
    })?;
    Ok((layout, toml::from_str(&text)?))
}

fn replay_problems(entry: &CrateEntry, layout: &Layout, modes: Modes) -> Vec<String> {
    let mut problems = Vec::new();
    if modes.local {
        problems.extend(tagged(
            &entry.name,
            "local clone",
            check_local(entry, layout),
        ));
    }
    if modes.online {
        problems.extend(tagged(&entry.name, "fresh tag", check_fresh(entry, layout)));
    }
    problems
}

fn tagged(name: &str, what: &str, result: Result<(), String>) -> Option<String> {
    result.err().map(|why| format!("{name}: {what}: {why}"))
}

fn patch_paths(entry: &CrateEntry, layout: &Layout) -> Vec<PathBuf> {
    entry
        .patch
        .iter()
        .map(|p| layout.upstream.join(&p.file))
        .collect()
}

fn text(error: GitError) -> String {
    error.to_string()
}

/// The patches apply, in order, to a fresh checkout of the upstream tag.
fn check_fresh(entry: &CrateEntry, layout: &Layout) -> Result<(), String> {
    let scratch = Scratch::new().map_err(text)?;
    replay(
        &scratch,
        &entry.upstream_repo,
        &entry.upstream_tag,
        &entry.upstream_commit,
        &patch_paths(entry, layout),
    )
    .map(drop)
    .map_err(text)
}

/// The local clone is clean, has the branch checked out, and the branch is exactly the tag plus
/// the listed patches: its non-merge commits since the tag are the patches in order (same count,
/// each commit's patch-id equal to its file's), and its tree is the replay's. The patches may sit
/// in a linear run or be merged in from topic branches (a branch two projects share); the tree
/// comparison is what rules out a merge that carries a change of its own.
fn check_local(entry: &CrateEntry, layout: &Layout) -> Result<(), String> {
    if entry.local_clone.is_empty() || entry.local_branch.is_empty() {
        return Err("local_clone and local_branch are not set in pins.toml".into());
    }
    let clone_dir = layout.clone_dir(entry);
    let clone = clone_dir.as_path();
    if !clone.join(".git").exists() {
        return Err(format!("{} is not a git clone", clone.display()));
    }
    let git_in = |args: &[&str]| git(clone, args, &[], None).map_err(text);
    if !git_in(&["status", "--porcelain"])?.is_empty() {
        return Err("the clone has uncommitted or untracked changes".into());
    }
    let head = git_in(&["symbolic-ref", "--short", "HEAD"])?;
    if head != entry.local_branch {
        return Err(format!("{head} is checked out, not {}", entry.local_branch));
    }
    let tag = git_in(&["rev-parse", &format!("{}^{{commit}}", entry.upstream_tag)])?;
    if tag != entry.upstream_commit {
        return Err(format!(
            "tag {} is {tag}, the ledger says {}",
            entry.upstream_tag, entry.upstream_commit
        ));
    }
    if git(
        clone,
        &["merge-base", "--is-ancestor", &tag, "HEAD"],
        &[],
        None,
    )
    .is_err()
    {
        return Err(format!("the branch is not based on {}", entry.upstream_tag));
    }
    let range = format!("{tag}..{}", entry.local_branch);
    let commits: Vec<String> = git_in(&[
        "rev-list",
        "--reverse",
        "--topo-order",
        "--no-merges",
        &range,
    ])?
    .lines()
    .map(str::to_owned)
    .collect();
    if commits.len() != entry.patch.len() {
        return Err(format!(
            "the branch has {} non-merge commit(s) over {}, pins.toml lists {} patch(es)",
            commits.len(),
            entry.upstream_tag,
            entry.patch.len()
        ));
    }
    for (commit, patch) in commits.iter().zip(&entry.patch) {
        same_change(
            clone,
            commit,
            &layout.upstream.join(&patch.file),
            &patch.file,
        )?;
    }
    let scratch = Scratch::new().map_err(text)?;
    let replayed = replay(
        &scratch,
        &clone.to_string_lossy(),
        &entry.upstream_tag,
        &entry.upstream_commit,
        &patch_paths(entry, layout),
    )
    .map_err(text)?;
    let tip = git_in(&["rev-parse", &format!("{}^{{tree}}", entry.local_branch)])?;
    if replayed == tip {
        Ok(())
    } else {
        Err(format!(
            "the branch tree {tip} differs from the tag plus patches {replayed}"
        ))
    }
}

/// A commit and a patch file carry the same change (`git patch-id --stable`).
fn same_change(clone: &Path, commit: &str, file: &Path, label: &str) -> Result<(), String> {
    let id = |bytes: &[u8]| -> Result<String, String> {
        let out = git(clone, &["patch-id", "--stable"], &[], Some(bytes)).map_err(text)?;
        Ok(out.split_whitespace().next().unwrap_or_default().to_owned())
    };
    let shown = git(clone, &["show", "--format=", "--patch", commit], &[], None).map_err(text)?;
    let from_file = std::fs::read(file).map_err(|e| format!("cannot read {label}: {e}"))?;
    if id(format!("{shown}\n").as_bytes())? == id(&from_file)? {
        Ok(())
    } else {
        Err(format!("commit {commit} does not match {label}"))
    }
}
