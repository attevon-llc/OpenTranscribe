//! `cargo xtask fixtures check|tighten` against a throwaway git repository.

#![expect(
    clippy::expect_used,
    reason = "helpers in an integration test file are not covered by allow-expect-in-tests; a failed setup is the failure"
)]

use std::path::Path;
use std::process::{Command, Output};

const BINARY: [u8; 4] = [0x7f, 0x00, 0x01, 0x02];

struct World {
    dir: tempfile::TempDir,
}

impl World {
    /// An `engine/` tree in a fresh repository with one tracked 4-byte binary and `budget`.
    fn new(budget: &str) -> Self {
        let dir = tempfile::tempdir().expect("tempdir");
        let world = Self { dir };
        world.git(&["init", "-q"]);
        world.write("engine/xtask/fixtures-budget.txt", budget.as_bytes());
        world.write("engine/crates/a/tests/fixtures/clip.bin", &BINARY);
        world.write("engine/crates/a/src/lib.rs", b"// text is free\n");
        world.git(&["add", "-A"]);
        world
    }

    fn root(&self) -> &Path {
        self.dir.path()
    }

    fn git(&self, args: &[&str]) {
        let out = Command::new("git")
            .args(args)
            .current_dir(self.root())
            .output()
            .expect("run git");
        assert!(out.status.success(), "git {args:?}: {out:?}");
    }

    fn write(&self, relative: &str, bytes: &[u8]) {
        let path = self.root().join(relative);
        std::fs::create_dir_all(path.parent().expect("parent")).expect("mkdir");
        std::fs::write(path, bytes).expect("write");
    }

    fn xtask(&self, task: &str) -> Output {
        Command::new(env!("CARGO_BIN_EXE_xtask"))
            .args(["fixtures", task, "--engine-dir"])
            .arg(self.root().join("engine"))
            .output()
            .expect("run xtask")
    }

    fn budget(&self) -> String {
        std::fs::read_to_string(self.root().join("engine/xtask/fixtures-budget.txt"))
            .expect("budget")
    }
}

fn stderr(out: &Output) -> String {
    String::from_utf8_lossy(&out.stderr).into_owned()
}

#[test]
fn a_total_at_the_budget_passes() {
    let world = World::new("# bytes\n4\n");
    let out = world.xtask("check");
    assert!(out.status.success(), "{}", stderr(&out));
}

#[test]
fn a_binary_planted_in_a_test_directory_fails_and_is_named() {
    let world = World::new("4\n");
    world.write("engine/crates/a/tests/fixtures/planted.wav", &[0u8; 1000]);
    world.git(&["add", "-A"]);
    let out = world.xtask("check");
    assert_eq!(out.status.code(), Some(1));
    let text = stderr(&out);
    assert!(
        text.contains("total 1004 bytes, over the budget of 4"),
        "{text}"
    );
    assert!(
        text.contains("crates/a/tests/fixtures/planted.wav"),
        "{text}"
    );
}

#[test]
fn text_and_untracked_files_do_not_count() {
    let world = World::new("4\n");
    world.write("engine/crates/a/tests/fixtures/untracked.bin", &[0u8; 50]);
    world.write("engine/crates/a/tests/golden.json", b"{\"a\": 1}\n");
    world.git(&["add", "engine/crates/a/tests/golden.json"]);
    let out = world.xtask("check");
    assert!(out.status.success(), "{}", stderr(&out));
}

#[test]
fn a_budget_above_the_total_fails_until_tightened_and_keeps_its_comments() {
    let world = World::new("# bytes of committed binaries\n10\n");
    let out = world.xtask("check");
    assert_eq!(out.status.code(), Some(1));
    assert!(
        stderr(&out).contains("fixtures tighten"),
        "{}",
        stderr(&out)
    );
    let out = world.xtask("tighten");
    assert!(out.status.success(), "{}", stderr(&out));
    assert_eq!(world.budget(), "# bytes of committed binaries\n4\n");
    assert!(world.xtask("check").status.success());
}

#[test]
fn tighten_never_raises_the_budget() {
    let world = World::new("3\n");
    let out = world.xtask("tighten");
    assert_eq!(out.status.code(), Some(1));
    assert_eq!(world.budget(), "3\n");
}
