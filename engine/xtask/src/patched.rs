//! `cargo xtask patched [--scratch <dir>] [--engine-dir <dir>] <cargo args...>`: one cargo
//! command in the engine workspace against the PATCHED upstream crates, the way the engine image
//! builds (`engine/docker/Dockerfile`; `engine/README.md`, "Patched upstream crates").
//!
//! The ledger crates are vendored (crates.io package plus `engine/upstream/patches`, each checked
//! against its `pins.toml` sha256) to `<scratch>/current`, replaced only when the patched content
//! changed so cargo reuses its build. Every vendored crate then reaches cargo as a command-line
//! `[patch]`, so `engine/Cargo.toml` and `engine/.cargo` stay untouched. A path patch changes
//! `Cargo.lock`, so the command runs `--offline` instead of `--locked` and `Cargo.lock` is
//! restored afterwards, whatever the command's outcome. The exit status is cargo's.
//!
//! Needed by anything that LOADS the speakrs models: `ot-engine-diar` refuses a speakrs without
//! the U16 patch, so a `--locked` build against crates.io cannot load them.

use std::ffi::{OsStr, OsString};
use std::path::{Path, PathBuf};
use std::process::Command;

/// A parsed `patched` command line.
#[derive(Debug, PartialEq, Eq)]
pub(crate) struct Request {
    /// Where the vendored crates live between runs; `None` is `<repo>/.claude/tmp/engine-patched`.
    pub scratch: Option<PathBuf>,
    /// The engine workspace root; `None` is the one this xtask was built from.
    pub engine: Option<PathBuf>,
    /// The cargo subcommand and its arguments.
    pub cargo: Vec<String>,
}

/// What can stop the run before cargo's own status is known.
#[derive(Debug, thiserror::Error)]
pub(crate) enum PatchedError {
    /// A file or directory step failed.
    #[error("{what} {path}: {source}")]
    Io {
        /// The step.
        what: &'static str,
        /// The path it touched.
        path: PathBuf,
        /// The cause.
        #[source]
        source: std::io::Error,
    },
    /// `cargo fetch` or the vendoring failed.
    #[error("vendoring the patched crates failed: {0}")]
    Vendor(String),
}

/// Parses the arguments after `patched`; the first one that is not a flag of this task starts
/// the cargo command.
pub(crate) fn parse(args: &[&str]) -> Result<Request, String> {
    let (mut scratch, mut engine) = (None, None);
    let mut rest = args;
    loop {
        match rest {
            ["--scratch", dir, tail @ ..] => {
                scratch = Some(PathBuf::from(dir));
                rest = tail;
            }
            ["--engine-dir", dir, tail @ ..] => {
                engine = Some(PathBuf::from(dir));
                rest = tail;
            }
            ["--scratch" | "--engine-dir"] => {
                return Err("--scratch and --engine-dir need a directory".to_owned());
            }
            [] => return Err("patched needs a cargo command".to_owned()),
            cargo => {
                return Ok(Request {
                    scratch,
                    engine,
                    cargo: cargo.iter().map(|arg| (*arg).to_owned()).collect(),
                });
            }
        }
    }
}

fn io(what: &'static str, path: &Path) -> impl FnOnce(std::io::Error) -> PatchedError {
    let path = path.to_path_buf();
    move |source| PatchedError::Io { what, path, source }
}

/// Every file under `root`, relative and sorted, with its bytes.
fn tree(root: &Path) -> std::io::Result<Vec<(PathBuf, Vec<u8>)>> {
    let mut files = Vec::new();
    let mut pending = vec![root.to_path_buf()];
    while let Some(dir) = pending.pop() {
        for entry in std::fs::read_dir(&dir)? {
            let path = entry?.path();
            if path.is_dir() {
                pending.push(path);
            } else {
                let relative = path.strip_prefix(root).unwrap_or(&path).to_path_buf();
                files.push((relative, std::fs::read(&path)?));
            }
        }
    }
    files.sort();
    Ok(files)
}

/// One `--config patch.crates-io.<crate>.path="<dir>"` pair per vendored crate, sorted by name.
fn patch_args(vendor: &Path) -> std::io::Result<Vec<OsString>> {
    let mut crates: Vec<PathBuf> = std::fs::read_dir(vendor)?
        .filter_map(|entry| entry.ok().map(|e| e.path()))
        .filter(|path| path.join("Cargo.toml").is_file())
        .collect();
    crates.sort();
    let mut args = Vec::new();
    for path in crates {
        let Some(name) = path.file_name() else {
            continue;
        };
        let mut value = OsString::from("patch.crates-io.");
        value.push(name);
        value.push(".path=\"");
        value.push(&path);
        value.push("\"");
        args.push(OsString::from("--config"));
        args.push(value);
    }
    Ok(args)
}

/// Puts `Cargo.lock` back when dropped, so a panic or an early return restores it too.
struct LockGuard {
    path: PathBuf,
    saved: Vec<u8>,
}

impl Drop for LockGuard {
    fn drop(&mut self) {
        if let Err(error) = std::fs::write(&self.path, &self.saved) {
            eprintln!(
                "xtask patched: cannot restore {}: {error}",
                self.path.display()
            );
        }
    }
}

/// Vendors with `vendor(out)`, then runs `<cargo> --offline <sub> <patches> <rest>` in `engine`
/// and returns its exit status (1 when a signal ended it).
///
/// # Errors
///
/// A file step failed, or `cargo fetch` / the vendoring did.
pub(crate) fn run_with(
    engine: &Path,
    scratch: &Path,
    cargo: &OsStr,
    command: &[String],
    vendor: impl FnOnce(&Path) -> Result<(), String>,
) -> Result<u8, PatchedError> {
    let Some((sub, rest)) = command.split_first() else {
        return Err(PatchedError::Vendor("no cargo command".to_owned()));
    };
    std::fs::create_dir_all(scratch).map_err(io("cannot create", scratch))?;
    // Cargo runs from inside the engine directory; a relative path would resolve there instead.
    let scratch = scratch
        .canonicalize()
        .map_err(io("cannot resolve", scratch))?;
    let engine = engine
        .canonicalize()
        .map_err(io("cannot resolve", engine))?;

    let fetched = Command::new(cargo)
        .args(["fetch", "--locked", "-q"])
        .current_dir(&engine)
        .status()
        .map_err(io("cannot run cargo in", &engine))?;
    if !fetched.success() {
        return Err(PatchedError::Vendor(format!("cargo fetch: {fetched}")));
    }
    let staging = tempfile::Builder::new()
        .prefix("vendor.")
        .tempdir_in(&scratch)
        .map_err(io("cannot create a staging directory in", &scratch))?;
    vendor(staging.path()).map_err(PatchedError::Vendor)?;
    // The vendored tree keeps one path while its content is unchanged, so cargo reuses its build.
    let current = scratch.join("current");
    let unchanged = current.is_dir()
        && tree(staging.path()).map_err(io("cannot read", staging.path()))?
            == tree(&current).map_err(io("cannot read", &current))?;
    if !unchanged {
        if current.exists() {
            std::fs::remove_dir_all(&current).map_err(io("cannot remove", &current))?;
        }
        let staged = staging.keep();
        std::fs::rename(&staged, &current)
            .map_err(io("cannot move the vendored tree to", &current))?;
    }

    let lock = engine.join("Cargo.lock");
    let guard = LockGuard {
        saved: std::fs::read(&lock).map_err(io("cannot read", &lock))?,
        path: lock,
    };
    // The patch goes right AFTER the subcommand: an external subcommand (cargo-clippy) drops
    // global options placed before it, and nothing may land after a `--` meant for a test binary
    // or a lint.
    let status = Command::new(cargo)
        .arg("--offline")
        .arg(sub)
        .args(patch_args(&current).map_err(io("cannot read", &current))?)
        .args(rest)
        .current_dir(&engine)
        .status()
        .map_err(io("cannot run cargo in", &engine))?;
    drop(guard);
    Ok(status
        .code()
        .and_then(|code| u8::try_from(code).ok())
        .unwrap_or(1))
}

/// The registry sources cargo extracted: `$CARGO_HOME/registry/src`, else `~/.cargo/...`.
fn registry_src() -> PathBuf {
    let home = std::env::var_os("CARGO_HOME").map_or_else(
        || PathBuf::from(std::env::var_os("HOME").unwrap_or_default()).join(".cargo"),
        PathBuf::from,
    );
    home.join("registry").join("src")
}

/// Runs the request with the real cargo and the real ledger; `workspace` is the default engine
/// root.
///
/// # Errors
///
/// See [`run_with`].
pub(crate) fn run(request: &Request, workspace: &Path) -> Result<u8, PatchedError> {
    let engine = request.engine.as_deref().unwrap_or(workspace);
    let scratch = request.scratch.clone().unwrap_or_else(|| {
        engine
            .parent()
            .unwrap_or(engine)
            .join(".claude/tmp/engine-patched")
    });
    let cargo = std::env::var_os("CARGO").unwrap_or_else(|| OsString::from("cargo"));
    run_with(engine, &scratch, &cargo, &request.cargo, |out| {
        crate::upstream::vendor(engine, &registry_src(), out)
            .map(|_| ())
            .map_err(|error| error.to_string())
    })
}

#[cfg(test)]
mod tests {
    use std::os::unix::fs::PermissionsExt;
    use std::path::{Path, PathBuf};

    use super::{Request, parse, run_with};

    /// A stand-in cargo: appends its argv, one line per call, to `calls` beside itself, rewrites
    /// `Cargo.lock` the way a path patch does, and exits with `status` on any call but `fetch`.
    const FAKE_CARGO: &str = "#!/bin/bash\n\
        echo \"$*\" >> \"$(dirname \"$0\")/calls\"\n\
        [[ \"$1\" == fetch ]] && exit 0\n\
        echo '# patched' > Cargo.lock\n\
        exit STATUS\n";

    /// Linux refuses to exec a file while any process holds it open for writing (`ETXTBSY`), and a
    /// fork on another test thread inherits that descriptor for an instant. Worlds run one at a
    /// time, so no fork overlaps another world's write of its fake cargo.
    static ONE_WORLD: std::sync::Mutex<()> = std::sync::Mutex::new(());

    struct World {
        dir: tempfile::TempDir,
        _one: std::sync::MutexGuard<'static, ()>,
    }

    impl World {
        fn new(status: u8) -> Self {
            let one = ONE_WORLD
                .lock()
                .unwrap_or_else(std::sync::PoisonError::into_inner);
            let dir = tempfile::tempdir().expect("tempdir");
            std::fs::create_dir(dir.path().join("engine")).expect("engine dir");
            std::fs::write(dir.path().join("engine/Cargo.lock"), "# lock\n").expect("lock");
            let cargo = dir.path().join("cargo");
            std::fs::write(&cargo, FAKE_CARGO.replace("STATUS", &status.to_string()))
                .expect("fake cargo");
            std::fs::set_permissions(&cargo, std::fs::Permissions::from_mode(0o755))
                .expect("chmod");
            Self { dir, _one: one }
        }

        fn path(&self, relative: &str) -> PathBuf {
            self.dir.path().join(relative)
        }

        /// Runs `cargo xtask patched <command>` against the fake, vendoring one crate.
        fn run(&self, scratch: &Path, command: &[&str]) -> u8 {
            let command: Vec<String> = command.iter().map(|s| (*s).to_owned()).collect();
            run_with(
                &self.path("engine"),
                scratch,
                self.path("cargo").as_os_str(),
                &command,
                |out| {
                    std::fs::create_dir_all(out.join("fakecrate")).map_err(|e| e.to_string())?;
                    std::fs::write(out.join("fakecrate/Cargo.toml"), "[package]\n")
                        .map_err(|e| e.to_string())
                },
            )
            .expect("run")
        }

        /// The argv of the patched cargo call (the one after `fetch`).
        fn patched_call(&self) -> Vec<String> {
            let calls = std::fs::read_to_string(self.path("calls")).expect("calls");
            let line = calls.lines().last().expect("a call");
            line.split(' ').map(str::to_owned).collect()
        }
    }

    #[test]
    fn the_flags_of_the_task_end_at_the_cargo_subcommand() {
        assert_eq!(
            parse(&["--scratch", "s", "test", "-p", "x", "--", "--scratch"]),
            Ok(Request {
                scratch: Some(PathBuf::from("s")),
                engine: None,
                cargo: ["test", "-p", "x", "--", "--scratch"]
                    .map(str::to_owned)
                    .to_vec(),
            })
        );
        assert!(parse(&[]).is_err());
        assert!(parse(&["--scratch"]).is_err());
        assert!(parse(&["--engine-dir", "e"]).is_err());
    }

    #[test]
    fn every_vendored_crate_is_patched_by_an_absolute_path_that_exists() {
        let world = World::new(0);
        assert_eq!(world.run(&world.path("scratch/patched"), &["check"]), 0);
        let call = world.patched_call();
        let patches: Vec<&String> = call
            .iter()
            .filter(|arg| arg.starts_with("patch.crates-io."))
            .collect();
        assert_eq!(patches.len(), 1, "{call:?}");
        let (key, value) = patches[0].split_once('=').expect("key=value");
        assert_eq!(key, "patch.crates-io.fakecrate.path");
        let path = PathBuf::from(value.trim_matches('"'));
        assert!(path.is_absolute(), "{path:?}");
        assert!(path.join("Cargo.toml").is_file(), "{path:?} holds no crate");
        assert!(!world.path("engine/scratch").exists());
    }

    #[test]
    fn the_patch_sits_after_the_subcommand_and_before_the_double_dash() {
        // `cargo --config X clippy` hands off to cargo-clippy, which drops global --config flags.
        let world = World::new(0);
        world.run(
            &world.path("scratch"),
            &["clippy", "-p", "x", "--", "-D", "warnings"],
        );
        let call = world.patched_call();
        let patch = call
            .iter()
            .position(|arg| arg.starts_with("patch.crates-io."))
            .expect("a patch");
        let sub = call.iter().position(|arg| arg == "clippy").expect("clippy");
        let dashes = call.iter().position(|arg| arg == "--").expect("--");
        assert_eq!(call[0], "--offline");
        assert!(sub < patch && patch < dashes, "{call:?}");
    }

    #[test]
    fn cargo_lock_is_restored_and_the_status_is_cargos_even_when_it_fails() {
        let world = World::new(101);
        assert_eq!(world.run(&world.path("scratch"), &["test"]), 101);
        assert_eq!(
            std::fs::read_to_string(world.path("engine/Cargo.lock")).expect("lock"),
            "# lock\n"
        );
    }

    #[test]
    fn an_unchanged_vendored_tree_keeps_its_directory() {
        let world = World::new(0);
        let scratch = world.path("scratch");
        world.run(&scratch, &["check"]);
        let marker = scratch.join("current/fakecrate/built");
        std::fs::write(&marker, "x").expect("marker");
        // The marker makes the trees differ, so this run replaces it; the next one keeps it.
        world.run(&scratch, &["check"]);
        assert!(!marker.exists());
        let before = std::fs::metadata(scratch.join("current/fakecrate/Cargo.toml"))
            .and_then(|m| m.modified())
            .expect("mtime");
        world.run(&scratch, &["check"]);
        let after = std::fs::metadata(scratch.join("current/fakecrate/Cargo.toml"))
            .and_then(|m| m.modified())
            .expect("mtime");
        assert_eq!(before, after);
        let leftovers = std::fs::read_dir(&scratch).expect("scratch").count();
        assert_eq!(leftovers, 1, "staging directories left behind");
    }
}
