//! `cargo xtask upstream vendor`: the patched source of every crate in `pins.toml`, made from the
//! crates.io package of its tag plus the ledger's patch files, with no clone and no host path.
//!
//! The engine image builds against these (engine/docker/Dockerfile): Cargo has already fetched
//! the package at the version `Cargo.lock` pins (and checked its checksum), so the only inputs are
//! that package and the patch files committed under `engine/upstream/patches/`. Each patch is
//! checked against its `pins.toml` sha256 before it is applied, and a patch file the ledger does
//! not list stops the run, so the image carries exactly what the ledger records. `git apply`
//! (the Pro Git book, "git apply") applies them in ledger order.
//!
//! A crate that lives in a subdirectory of its repository (`package_dir`, such as
//! `crates/cudakit`) has patches whose paths start there, and that may also change files outside
//! the crate. Its package is therefore laid out at that path in a scratch tree, the patches are
//! applied with `git apply --include=<package_dir>/*` (git's own filter, "git apply" manual page:
//! `--include=<path-pattern>`), and the crate directory is moved to `<out>/<crate>`.

use std::path::{Path, PathBuf};

use super::UpstreamError;
use super::git::git;
use super::ledger::{CrateEntry, Layout, Ledger, patch_files, sha256_hex};

/// Writes `<out>/<crate>` for every ledger crate with at least one patch, from the package
/// `<registry_src>/<index>/<crate>-<version>` (Cargo's extracted crates.io sources). Returns the
/// crates written.
///
/// # Errors
///
/// [`UpstreamError::Problems`]: a package that is not in `registry_src`, a patch whose sha256
/// differs from the ledger, an unlisted patch file, an output directory that already exists, or
/// a patch that does not apply.
pub(super) fn vendor(
    ledger: &Ledger,
    layout: &Layout,
    registry_src: &Path,
    out: &Path,
) -> Result<Vec<String>, UpstreamError> {
    let mut written = Vec::new();
    for entry in ledger.crates.iter().filter(|entry| !entry.patch.is_empty()) {
        vendor_crate(entry, layout, registry_src, out)
            .map_err(|why| UpstreamError::Problems(vec![format!("{}: {why}", entry.name)]))?;
        written.push(entry.name.clone());
    }
    Ok(written)
}

fn vendor_crate(
    entry: &CrateEntry,
    layout: &Layout,
    registry_src: &Path,
    out: &Path,
) -> Result<(), String> {
    let patches = checked_patches(entry, layout)?;
    let version = entry
        .upstream_tag
        .strip_prefix('v')
        .unwrap_or(&entry.upstream_tag);
    let package = find_package(registry_src, &entry.name, version)?;
    let dest = out.join(&entry.name);
    if dest.exists() {
        return Err(format!(
            "{} already exists; remove it first",
            dest.display()
        ));
    }
    // `--exclude=<path>/*` drops the changes under a path the package does not ship.
    let excludes: Vec<String> = entry
        .outside_package
        .iter()
        .map(|path| format!("--exclude={path}/*"))
        .collect();
    if entry.package_dir.is_empty() {
        let made = patched_copy(&package, &dest, &dest, &excludes, &patches);
        // A crate whose patches did not apply is the unpatched package: leave nothing behind.
        if made.is_err() {
            drop(std::fs::remove_dir_all(&dest));
        }
        return made;
    }
    let tree = out.join(format!(".{}-tree", entry.name));
    if tree.exists() {
        return Err(format!(
            "{} already exists; remove it first",
            tree.display()
        ));
    }
    let crate_dir = tree.join(&entry.package_dir);
    let mut filters = vec![format!("--include={}/*", entry.package_dir)];
    filters.extend(excludes);
    let made = patched_copy(&package, &tree, &crate_dir, &filters, &patches).and_then(|()| {
        std::fs::rename(&crate_dir, &dest)
            .map_err(|e| format!("moving {} to {}: {e}", crate_dir.display(), dest.display()))
    });
    // The scratch tree holds nothing once the crate is moved out, or a failed attempt.
    drop(std::fs::remove_dir_all(&tree));
    made
}

/// Copies `package` to `crate_dir` inside `tree` (the same directory for a crate at its
/// repository's root) and applies `patches` there with `filters` as the path filters.
fn patched_copy(
    package: &Path,
    tree: &Path,
    crate_dir: &Path,
    filters: &[String],
    patches: &[PathBuf],
) -> Result<(), String> {
    copy_tree(package, crate_dir).map_err(|e| format!("copying {}: {e}", package.display()))?;
    // A repository of its own at `tree` ends git's search there. `git apply` run inside a
    // repository applies only to paths below the current directory and that repository's view,
    // and it exits 0 with nothing applied when the target is elsewhere (git-apply(1): "When
    // running from a subdirectory in a repository, patched paths outside the directory are
    // ignored"); a ceiling directory does not hold for a relative `--out`.
    git(tree, &["init", "--quiet"], &[], None).map_err(|e| e.to_string())?;
    for patch in patches {
        let file = patch.to_string_lossy();
        let mut apply = vec!["apply"];
        apply.extend(filters.iter().map(String::as_str));
        apply.extend(["--", &file]);
        git(tree, &apply, &[], None).map_err(|e| e.to_string())?;
        // Reverse-checking proves every hunk is now in the tree (git-apply(1) `--check`,
        // `--reverse`): an apply that skipped a path fails here instead of shipping unpatched.
        let mut landed = vec!["apply", "--check", "--reverse"];
        landed.extend(filters.iter().map(String::as_str));
        landed.extend(["--", &file]);
        git(tree, &landed, &[], None)
            .map_err(|e| format!("{} did not land in the tree: {e}", file_name(patch)))?;
    }
    std::fs::remove_dir_all(tree.join(".git")).map_err(|e| format!("removing .git: {e}"))
}

fn file_name(path: &Path) -> String {
    path.file_name()
        .map_or_else(String::new, |n| n.to_string_lossy().into_owned())
}

/// The listed patches as absolute paths, each matching its ledger sha256; an unlisted patch
/// file is an error.
fn checked_patches(entry: &CrateEntry, layout: &Layout) -> Result<Vec<PathBuf>, String> {
    let mut paths = Vec::new();
    for patch in &entry.patch {
        let path = layout.upstream.join(&patch.file);
        let actual = sha256_hex(&path).map_err(|e| format!("cannot read {}: {e}", patch.file))?;
        if actual != patch.sha256 {
            return Err(format!(
                "{} sha256 is {actual}, pins.toml says {}",
                patch.file, patch.sha256
            ));
        }
        let absolute = std::fs::canonicalize(&path)
            .map_err(|e| format!("cannot resolve {}: {e}", patch.file))?;
        paths.push(absolute);
    }
    let dir = layout.upstream.join("patches").join(&entry.name);
    for file in patch_files(&dir) {
        let listed = entry.patch.iter().any(|p| {
            Path::new(&p.file)
                .file_name()
                .is_some_and(|name| *name == *file)
        });
        if !listed {
            return Err(format!(
                "{file} is in patches/{}/ but not in pins.toml",
                entry.name
            ));
        }
    }
    Ok(paths)
}

/// `<registry_src>/<any index>/<name>-<version>`.
fn find_package(registry_src: &Path, name: &str, version: &str) -> Result<PathBuf, String> {
    let wanted = format!("{name}-{version}");
    std::fs::read_dir(registry_src)
        .map_err(|e| format!("cannot read {}: {e}", registry_src.display()))?
        .flatten()
        .map(|index| index.path().join(&wanted))
        .find(|candidate| candidate.join("Cargo.toml").is_file())
        .ok_or_else(|| {
            format!(
                "no crates.io package {wanted} under {}; run `cargo fetch --locked` first",
                registry_src.display()
            )
        })
}

/// Copies the regular files and directories under `from` into `to` (a crates.io package has no
/// symlinks). Cargo's extraction marker `.cargo-ok` is left behind.
fn copy_tree(from: &Path, to: &Path) -> std::io::Result<()> {
    std::fs::create_dir_all(to)?;
    for entry in std::fs::read_dir(from)? {
        let entry = entry?;
        let name = entry.file_name();
        if name == ".cargo-ok" {
            continue;
        }
        let kind = entry.file_type()?;
        if kind.is_dir() {
            copy_tree(&entry.path(), &to.join(&name))?;
        } else if kind.is_file() {
            std::fs::copy(entry.path(), to.join(&name))?;
        }
    }
    Ok(())
}
