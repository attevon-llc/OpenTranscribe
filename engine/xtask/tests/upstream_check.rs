//! The pin checker against tiny git repositories built in a scratch directory.
//!
//! Each test builds an "upstream" repo (tag `v1`), a patch made with `git format-patch`, a local
//! "clone" whose branch is the tag plus that patch, a `pins.toml` and the proposals document,
//! then runs the real `xtask` binary and asserts on its exit status and message.

#![expect(
    clippy::expect_used,
    reason = "helpers in an integration test file are not covered by allow-expect-in-tests; a failed setup is the failure"
)]

use std::path::{Path, PathBuf};
use std::process::{Command, Output};

struct World {
    root: PathBuf,
}

fn git(dir: &Path, args: &[&str]) -> String {
    let out = Command::new("git")
        .args([
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "-c",
            "commit.gpgsign=false",
        ])
        .args(args)
        .current_dir(dir)
        .output()
        .expect("git runs");
    assert!(
        out.status.success(),
        "git {args:?}: {}",
        String::from_utf8_lossy(&out.stderr)
    );
    String::from_utf8_lossy(&out.stdout).trim().to_owned()
}

fn write(path: &Path, text: &str) {
    std::fs::create_dir_all(path.parent().expect("has parent")).expect("mkdir");
    std::fs::write(path, text).expect("write");
}

fn sha256(path: &Path) -> String {
    let out = Command::new("sha256sum")
        .arg(path)
        .output()
        .expect("sha256sum");
    String::from_utf8_lossy(&out.stdout)
        .split_whitespace()
        .next()
        .expect("hash")
        .to_owned()
}

impl World {
    /// `upstream/` at tag v1, `clone/` on branch `ot/x` = v1 + the patch, `engine/` ledger.
    fn new(name: &str) -> Self {
        let root = PathBuf::from(env!("CARGO_TARGET_TMPDIR")).join(name);
        std::fs::remove_dir_all(&root).ok();
        let up = root.join("upstream");
        std::fs::create_dir_all(&up).expect("mkdir");
        git(&up, &["init", "--quiet", "-b", "main"]);
        write(&up.join("lib.txt"), "one\ntwo\n");
        git(&up, &["add", "."]);
        git(&up, &["commit", "--quiet", "-m", "base"]);
        git(&up, &["tag", "v1"]);
        git(&root, &["clone", "--quiet", "upstream", "clone"]);
        let clone = root.join("clone");
        git(&clone, &["switch", "--quiet", "-c", "ot/x", "v1"]);
        write(&clone.join("lib.txt"), "one\ntwo\nthree\n");
        git(&clone, &["commit", "--quiet", "-am", "add three"]);
        let patches = root.join("engine/upstream/patches/demo");
        std::fs::create_dir_all(&patches).expect("mkdir");
        git(
            &clone,
            &[
                "format-patch",
                "--quiet",
                "-1",
                "-o",
                patches.to_str().expect("utf8"),
            ],
        );
        let world = Self { root };
        world.write_ledger();
        write(
            &world.root.join("docs/design/v080_upstream_proposals.md"),
            "## U1: demo\n",
        );
        write(
            &world.root.join("engine/deny.toml"),
            "[sources]\nallow-git = []\n",
        );
        world
    }

    fn patch(&self) -> PathBuf {
        let dir = self.root.join("engine/upstream/patches/demo");
        let mut files: Vec<_> = std::fs::read_dir(dir)
            .expect("dir")
            .flatten()
            .map(|e| e.path())
            .collect();
        files.sort();
        files.remove(0)
    }

    fn write_ledger(&self) {
        let patch = self.patch();
        let name = patch.file_name().and_then(|n| n.to_str()).expect("name");
        let commit = git(&self.root.join("upstream"), &["rev-parse", "v1^{commit}"]);
        write(
            &self.root.join("engine/upstream/pins.toml"),
            &format!(
                "[[crate]]\nname = \"demo\"\nupstream_repo = \"file://{up}\"\nupstream_tag = \"v1\"\n\
                 upstream_commit = \"{commit}\"\nlocal_clone = \"{clone}\"\nlocal_branch = \"ot/x\"\n\n\
                 [[crate.patch]]\nfile = \"patches/demo/{name}\"\nsha256 = \"{sha}\"\nproposal = \"U1\"\nfork_by = \"wave-2\"\n",
                up = self.root.join("upstream").display(),
                clone = self.root.join("clone").display(),
                sha = sha256(&patch),
            ),
        );
    }

    fn check(&self, flags: &[&str]) -> Output {
        Command::new(env!("CARGO_BIN_EXE_xtask"))
            .args(["upstream", "check", "--engine-dir"])
            .arg(self.root.join("engine"))
            .args(flags)
            .output()
            .expect("xtask runs")
    }

    fn passes(&self, flags: &[&str]) {
        let out = self.check(flags);
        assert!(
            out.status.success(),
            "{}",
            String::from_utf8_lossy(&out.stderr)
        );
    }

    fn fails_with(&self, flags: &[&str], needle: &str) {
        let out = self.check(flags);
        let stderr = String::from_utf8_lossy(&out.stderr);
        assert!(
            !out.status.success(),
            "expected a failure mentioning {needle:?}"
        );
        assert!(stderr.contains(needle), "{needle:?} not in: {stderr}");
    }

    /// `registry/index.example/demo-1/`: the tag's files as `cargo fetch` extracts a package.
    fn registry(&self) -> PathBuf {
        let package = self.root.join("registry/index.example/demo-1");
        write(
            &package.join("Cargo.toml"),
            "[package]\nname = \"demo\"\nversion = \"1.0.0\"\n",
        );
        write(&package.join("lib.txt"), "one\ntwo\n");
        write(&package.join(".cargo-ok"), "{\"v\":1}");
        self.root.join("registry")
    }

    fn vendor(&self, registry: &Path) -> Output {
        Command::new(env!("CARGO_BIN_EXE_xtask"))
            .args(["upstream", "vendor", "--engine-dir"])
            .arg(self.root.join("engine"))
            .arg("--registry-src")
            .arg(registry)
            .arg("--out")
            .arg(self.root.join("vendored"))
            .output()
            .expect("xtask runs")
    }

    fn vendor_fails_with(&self, registry: &Path, needle: &str) {
        let out = self.vendor(registry);
        let stderr = String::from_utf8_lossy(&out.stderr);
        assert!(
            !out.status.success(),
            "expected a failure mentioning {needle:?}"
        );
        assert!(stderr.contains(needle), "{needle:?} not in: {stderr}");
        assert!(
            !self.root.join("vendored/demo/lib.txt").exists(),
            "a refused vendor left a crate behind"
        );
    }
}

#[test]
fn a_faithful_clone_passes_every_mode() {
    let world = World::new("faithful");
    world.passes(&["--offline", "--local", "--online"]);
}

#[test]
fn a_tampered_patch_fails_its_sha256() {
    let world = World::new("tampered");
    let patch = world.patch();
    let text = std::fs::read_to_string(&patch).expect("read");
    std::fs::write(&patch, text.replace("three", "THREE")).expect("write");
    world.fails_with(&["--offline"], "sha256 is");
}

#[test]
fn an_unlisted_patch_file_fails() {
    let world = World::new("unlisted");
    write(
        &world
            .root
            .join("engine/upstream/patches/demo/0002-extra.patch"),
        "x",
    );
    world.fails_with(&["--offline"], "not in pins.toml");
}

#[test]
fn a_draft_patch_is_ignored() {
    let world = World::new("draft");
    write(
        &world
            .root
            .join("engine/upstream/patches/demo/draft/0002-wip.patch"),
        "x",
    );
    world.passes(&["--offline"]);
}

#[test]
fn a_dirty_clone_fails() {
    let world = World::new("dirty");
    write(&world.root.join("clone/lib.txt"), "edited\n");
    world.fails_with(&["--local"], "uncommitted");
}

#[test]
fn an_untracked_file_in_the_clone_fails() {
    let world = World::new("untracked");
    write(&world.root.join("clone/new.txt"), "x");
    world.fails_with(&["--local"], "uncommitted");
}

#[test]
fn a_wrong_tag_commit_fails() {
    let world = World::new("wrongtag");
    let up = world.root.join("upstream");
    write(&up.join("lib.txt"), "one\ntwo\nmoved\n");
    git(&up, &["commit", "--quiet", "-am", "later"]);
    git(&up, &["tag", "-f", "v1"]);
    git(
        &world.root.join("clone"),
        &["fetch", "--quiet", "--tags", "--force", "origin"],
    );
    world.fails_with(&["--local"], "the ledger says");
}

#[test]
fn an_extra_commit_on_the_branch_fails() {
    let world = World::new("extra");
    let clone = world.root.join("clone");
    write(&clone.join("other.txt"), "x");
    git(&clone, &["add", "."]);
    git(&clone, &["commit", "--quiet", "-m", "unlisted change"]);
    world.fails_with(&["--local"], "lists 1 patch");
}

#[test]
fn a_commit_that_differs_from_its_patch_fails() {
    let world = World::new("differs");
    let clone = world.root.join("clone");
    write(&clone.join("lib.txt"), "one\ntwo\nfour\n");
    git(&clone, &["commit", "--quiet", "-a", "--amend", "--no-edit"]);
    world.fails_with(&["--local"], "does not match");
}

#[test]
fn the_wrong_branch_checked_out_fails() {
    let world = World::new("wrongbranch");
    git(&world.root.join("clone"), &["switch", "--quiet", "main"]);
    world.fails_with(&["--local"], "checked out");
}

#[test]
fn a_patch_without_held_pr_text_fails() {
    let world = World::new("noproposal");
    write(
        &world.root.join("docs/design/v080_upstream_proposals.md"),
        "## U9: other\n",
    );
    world.fails_with(&["--offline"], "no held PR text");
}

#[test]
fn a_reserved_fork_field_fails() {
    let world = World::new("fork");
    let ledger = world.root.join("engine/upstream/pins.toml");
    let text = std::fs::read_to_string(&ledger).expect("read");
    write(
        &ledger,
        &format!("{text}\n").replacen("local_branch", "fork_rev = \"abc\"\nlocal_branch", 1),
    );
    world.fails_with(&["--offline"], "reserved");
}

#[test]
fn a_git_source_allowlist_fails() {
    let world = World::new("allowgit");
    write(
        &world.root.join("engine/deny.toml"),
        "[sources]\nallow-git = [\"https://x\"]\n",
    );
    world.fails_with(&["--offline"], "allow-git");
}

#[test]
fn online_fails_when_the_patch_no_longer_applies() {
    let world = World::new("noapply");
    let up = world.root.join("upstream");
    // A new tag v1 whose content conflicts with the patch.
    write(&up.join("lib.txt"), "one\ntwo\nthree\nfour\n");
    git(&up, &["commit", "--quiet", "-am", "conflict"]);
    git(&up, &["tag", "-f", "v1"]);
    let commit = git(&up, &["rev-parse", "v1^{commit}"]);
    let ledger = world.root.join("engine/upstream/pins.toml");
    let text = std::fs::read_to_string(&ledger).expect("read");
    let old = text
        .lines()
        .find(|l| l.starts_with("upstream_commit"))
        .expect("line")
        .to_owned();
    write(
        &ledger,
        &text.replace(&old, &format!("upstream_commit = \"{commit}\"")),
    );
    world.fails_with(&["--online"], "fresh tag");
}

#[test]
fn vendor_applies_the_listed_patches_to_the_crates_io_package() {
    let world = World::new("vendor");
    let registry = world.registry();
    let out = world.vendor(&registry);
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    assert!(String::from_utf8_lossy(&out.stdout).contains("demo"));
    let vendored = world.root.join("vendored/demo");
    assert_eq!(
        std::fs::read_to_string(vendored.join("lib.txt")).expect("read"),
        "one\ntwo\nthree\n"
    );
    assert!(vendored.join("Cargo.toml").is_file());
    assert!(!vendored.join(".cargo-ok").exists());
    // The package in the registry is left as Cargo extracted it.
    assert_eq!(
        std::fs::read_to_string(registry.join("index.example/demo-1/lib.txt")).expect("read"),
        "one\ntwo\n"
    );
}

#[test]
fn vendor_refuses_a_tampered_patch() {
    let world = World::new("vendor-tampered");
    let registry = world.registry();
    let patch = world.patch();
    let text = std::fs::read_to_string(&patch).expect("read");
    std::fs::write(&patch, text.replace("three", "THREE")).expect("write");
    world.vendor_fails_with(&registry, "sha256 is");
}

#[test]
fn vendor_refuses_an_unlisted_patch() {
    let world = World::new("vendor-unlisted");
    let registry = world.registry();
    write(
        &world
            .root
            .join("engine/upstream/patches/demo/0002-extra.patch"),
        "x",
    );
    world.vendor_fails_with(&registry, "not in pins.toml");
}

#[test]
fn vendor_needs_the_fetched_package() {
    let world = World::new("vendor-unfetched");
    let empty = world.root.join("empty-registry");
    std::fs::create_dir_all(&empty).expect("mkdir");
    world.vendor_fails_with(&empty, "no crates.io package demo-1");
}
