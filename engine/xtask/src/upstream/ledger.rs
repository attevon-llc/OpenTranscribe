//! The pin ledger, `engine/upstream/pins.toml`, and the checks that need no git.
//!
//! One `[[crate]]` per avencera crate we patch, each with an ordered `[[crate.patch]]` list.
//! The patched source is a local clone (`local_clone`, branch `local_branch`) that Docker takes
//! as a build context. `local_clone` is relative to the clones directory, [`CLONES_ENV`] or by
//! default the directory holding the repository, so the ledger names no machine's paths.
//! `fork_repo` and `fork_rev` are reserved for a published fork and must stay empty until the
//! project publishes one. Parsing follows the `toml` crate's serde support
//! (<https://docs.rs/toml/1.2.3/toml/>), and unknown keys are rejected so a typo cannot hide.

use std::path::{Component, Path, PathBuf};

use serde::Deserialize;
use sha2::{Digest as _, Sha256};

/// The environment variable naming the directory the `local_clone` paths are relative to.
pub(super) const CLONES_ENV: &str = "OT_UPSTREAM_CLONES";

/// The whole ledger file.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Ledger {
    /// One entry per patched crate.
    #[serde(rename = "crate", default)]
    pub crates: Vec<CrateEntry>,
}

/// One patched crate.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct CrateEntry {
    /// Crate name; also the directory under `patches/`.
    pub name: String,
    /// Upstream git URL.
    pub upstream_repo: String,
    /// Upstream tag the patches apply to.
    pub upstream_tag: String,
    /// The commit that tag must resolve to.
    pub upstream_commit: String,
    /// The crate's directory inside the upstream repository, such as `crates/cudakit` in a
    /// workspace (empty: the repository root). The patches are made in the repository, so they
    /// may also change files outside the crate (a changelog, a guide) that its crates.io
    /// package does not ship; `vendor` applies only the changes under this directory.
    #[serde(default)]
    pub package_dir: String,
    /// Paths in the upstream repository that the crates.io package does not ship (other
    /// workspace members, developer tools). A patch that also changes them keeps the branch
    /// whole; `vendor` skips those changes, as it skips the files outside `package_dir`.
    #[serde(default)]
    pub outside_package: Vec<String>,
    /// Path of the local clone holding the patched branch, relative to the clones directory
    /// ([`Layout::clones`]; empty: no local clone).
    #[serde(default)]
    pub local_clone: String,
    /// The branch in that clone: `upstream_tag` plus the patches.
    #[serde(default)]
    pub local_branch: String,
    /// Reserved for a published fork; must be empty.
    #[serde(default)]
    pub fork_repo: String,
    /// Reserved for a published fork; must be empty.
    #[serde(default)]
    pub fork_rev: String,
    /// The patches, in the order they apply.
    #[serde(default)]
    pub patch: Vec<PatchEntry>,
}

/// One patch file.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct PatchEntry {
    /// Path relative to `engine/upstream/`.
    pub file: String,
    /// Hex sha256 of the file.
    pub sha256: String,
    /// The proposal id (`U1`): its held PR text is a `## U1:` heading in the proposals document.
    pub proposal: String,
    /// URL once a PR or issue is open.
    #[serde(default)]
    pub upstream_pr: String,
    /// When the patch must move into a fork if unmerged.
    #[serde(default)]
    pub fork_by: String,
}

/// Where the ledger's inputs live, from the engine workspace root.
pub(super) struct Layout {
    /// `engine/upstream/`.
    pub upstream: PathBuf,
    /// `engine/deny.toml`.
    pub deny: PathBuf,
    /// `docs/design/v080_upstream_proposals.md`.
    pub proposals: PathBuf,
    /// The directory the `local_clone` paths are relative to: [`CLONES_ENV`] when set, else
    /// the directory holding the repository (clones sit beside it).
    pub clones: PathBuf,
}

/// The main checkout `repo` belongs to: itself, or for a linked worktree (which may sit inside
/// the main checkout) the directory holding the shared git directory. `repo` when it is not the
/// root of a git work tree (a directory merely nested in some other repository is not a
/// checkout of it) or when git cannot say.
fn main_checkout(repo: &Path) -> PathBuf {
    let git = |args: &[&str]| {
        std::process::Command::new("git")
            .arg("-C")
            .arg(repo)
            .args(["rev-parse", "--path-format=absolute"])
            .args(args)
            .output()
            .ok()
            .filter(|out| out.status.success())
            .and_then(|out| String::from_utf8(out.stdout).ok())
            .map(|text| PathBuf::from(text.trim()))
    };
    let is_root = git(&["--show-toplevel"])
        .zip(repo.canonicalize().ok())
        .is_some_and(|(top, repo)| top.canonicalize().is_ok_and(|top| top == repo));
    if !is_root {
        return repo.to_path_buf();
    }
    git(&["--git-common-dir"])
        .and_then(|dir| dir.parent().map(Path::to_path_buf))
        .unwrap_or_else(|| repo.to_path_buf())
}

impl Layout {
    /// The layout under an engine workspace root.
    #[must_use]
    pub(super) fn new(engine: &Path) -> Self {
        Self::new_with_clones(
            engine,
            std::env::var_os(CLONES_ENV).filter(|dir| !dir.is_empty()),
        )
    }

    /// [`Layout::new`] with the clones directory given (`None`: beside the main checkout).
    fn new_with_clones(engine: &Path, clones: Option<std::ffi::OsString>) -> Self {
        let repo = engine.parent().unwrap_or(engine);
        let clones = clones.map_or_else(
            || {
                let main = main_checkout(repo);
                main.parent().unwrap_or(&main).to_path_buf()
            },
            PathBuf::from,
        );
        Self {
            upstream: engine.join("upstream"),
            deny: engine.join("deny.toml"),
            proposals: repo.join("docs/design/v080_upstream_proposals.md"),
            clones,
        }
    }

    /// Where an entry's local clone is.
    #[must_use]
    pub(super) fn clone_dir(&self, entry: &CrateEntry) -> PathBuf {
        self.clones.join(&entry.local_clone)
    }
}

/// Hex sha256 of a file.
///
/// # Errors
///
/// The file cannot be read.
pub(super) fn sha256_hex(path: &Path) -> Result<String, std::io::Error> {
    let bytes = std::fs::read(path)?;
    Ok(Sha256::digest(&bytes)
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect())
}

/// The `.patch` files directly inside `dir` (a `draft/` subdirectory is not looked into).
#[must_use]
pub(super) fn patch_files(dir: &Path) -> Vec<String> {
    let mut names: Vec<String> = std::fs::read_dir(dir)
        .into_iter()
        .flatten()
        .flatten()
        .filter(|entry| entry.path().is_file())
        .filter_map(|entry| entry.file_name().into_string().ok())
        .filter(|name| Path::new(name).extension().is_some_and(|e| e == "patch"))
        .collect();
    names.sort();
    names
}

/// Every problem the ledger has that needs no git: files, hashes, order, proposals, reserved
/// fields and the `deny.toml` git-source allowlist.
#[must_use]
pub(super) fn offline_problems(ledger: &Ledger, layout: &Layout) -> Vec<String> {
    let proposals = std::fs::read_to_string(&layout.proposals).unwrap_or_default();
    let mut problems = Vec::new();
    for entry in &ledger.crates {
        problems.extend(crate_problems(entry, layout, &proposals));
    }
    problems.extend(deny_problems(layout));
    problems
}

fn crate_problems(entry: &CrateEntry, layout: &Layout, proposals: &str) -> Vec<String> {
    let name = &entry.name;
    let mut problems = Vec::new();
    if !entry.fork_repo.is_empty() || !entry.fork_rev.is_empty() {
        problems.push(format!(
            "{name}: fork_repo and fork_rev are reserved; no published fork is allowed yet"
        ));
    }
    let relative = Path::new(&entry.package_dir)
        .components()
        .all(|part| matches!(part, Component::Normal(_)));
    if !relative || entry.package_dir.ends_with('/') {
        problems.push(format!(
            "{name}: package_dir {:?} must be a relative path inside the repository, without \
             `..` or a trailing slash",
            entry.package_dir
        ));
    }
    if Path::new(&entry.local_clone).is_absolute() {
        problems.push(format!(
            "{name}: local_clone must be a relative path under the clones directory \
             (${CLONES_ENV}, default: the directory holding the repository), not {:?}",
            entry.local_clone
        ));
    }
    for path in &entry.outside_package {
        let relative = Path::new(path)
            .components()
            .all(|part| matches!(part, Component::Normal(_)));
        if !relative || path.is_empty() || path.ends_with('/') {
            problems.push(format!(
                "{name}: outside_package {path:?} must be a relative path inside the repository, \
                 without `..` or a trailing slash"
            ));
        }
    }
    let listed: Vec<&str> = entry.patch.iter().map(|p| p.file.as_str()).collect();
    if listed.windows(2).any(|pair| pair[0] >= pair[1]) {
        problems.push(format!("{name}: patches are not listed in file-name order"));
    }
    for patch in &entry.patch {
        problems.extend(patch_problems(name, patch, layout, proposals));
    }
    let dir = layout.upstream.join("patches").join(name);
    for file in patch_files(&dir) {
        if !listed
            .iter()
            .any(|l| Path::new(l).file_name().is_some_and(|f| *f == *file))
        {
            problems.push(format!(
                "{name}: {file} is in patches/{name}/ but not in pins.toml"
            ));
        }
    }
    problems
}

fn patch_problems(name: &str, patch: &PatchEntry, layout: &Layout, proposals: &str) -> Vec<String> {
    let mut problems = Vec::new();
    let path = layout.upstream.join(&patch.file);
    match sha256_hex(&path) {
        Err(error) => problems.push(format!("{name}: cannot read {}: {error}", patch.file)),
        Ok(actual) if actual != patch.sha256 => problems.push(format!(
            "{name}: {} sha256 is {actual}, pins.toml says {}",
            patch.file, patch.sha256
        )),
        Ok(_) => {}
    }
    if patch.fork_by.is_empty() {
        problems.push(format!("{name}: {} has no fork_by date", patch.file));
    }
    if !patch.upstream_pr.is_empty()
        && !patch
            .upstream_pr
            .starts_with("https://github.com/avencera/")
    {
        problems.push(format!(
            "{name}: {} upstream_pr is not an avencera GitHub URL: {}",
            patch.file, patch.upstream_pr
        ));
    }
    let heading = format!("## {}:", patch.proposal);
    if !proposals.lines().any(|line| line.starts_with(&heading)) {
        problems.push(format!(
            "{name}: {} has no held PR text: no `{heading}` heading in the proposals document",
            patch.file
        ));
    }
    problems
}

/// `deny.toml` may allow git sources only for published forks, and none is allowed yet.
fn deny_problems(layout: &Layout) -> Vec<String> {
    let text = std::fs::read_to_string(&layout.deny).unwrap_or_default();
    let allowed = text.parse::<toml::Table>().ok().and_then(|table| {
        table
            .get("sources")?
            .get("allow-git")?
            .as_array()
            .map(Vec::len)
    });
    match allowed {
        Some(0) => Vec::new(),
        _ => vec!["deny.toml: sources.allow-git must be an empty list (no published fork)".into()],
    }
}

#[cfg(test)]
mod clone_root_tests {
    use super::*;
    use std::process::Command;

    fn git(dir: &Path, args: &[&str]) {
        let status = Command::new("git")
            .arg("-C")
            .arg(dir)
            .args(args)
            .status()
            .unwrap();
        assert!(status.success(), "git {args:?}");
    }

    /// From a linked worktree the clones still sit beside the main checkout, not beside the
    /// worktree inside it.
    #[test]
    fn a_worktree_finds_the_clones_beside_its_main_checkout() {
        let root = tempfile::tempdir().unwrap();
        let main = root.path().join("app");
        std::fs::create_dir_all(main.join("engine")).unwrap();
        git(&main, &["init", "-q"]);
        git(
            &main,
            &[
                "-c",
                "user.email=t@example.invalid",
                "-c",
                "user.name=t",
                "commit",
                "-q",
                "--allow-empty",
                "-m",
                "init",
            ],
        );
        let worktree = main.join(".claude/worktrees/lane");
        git(
            &main,
            &[
                "worktree",
                "add",
                "-q",
                "--detach",
                worktree.to_str().unwrap(),
            ],
        );
        std::fs::create_dir_all(worktree.join("engine")).unwrap();
        let layout = Layout::new_with_clones(&worktree.join("engine"), None);
        assert_eq!(
            layout.clones.canonicalize().unwrap(),
            root.path().canonicalize().unwrap()
        );
    }
}
