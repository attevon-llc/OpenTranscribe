//! `cargo xtask <task>`: repository chores for the engine workspace.
//!
//! Each lane adds its own task (proto generation, kernel checks, the upstream pin checker) as a
//! module; this entry point only parses the command line and dispatches.

#![forbid(unsafe_code)]

mod fixtures;
mod kernels;
mod licences;
mod patched;
mod upstream;

use std::path::PathBuf;
use std::process::ExitCode;

const USAGE: &str = "usage: cargo xtask <task>\n\n\
tasks:\n  licences [--check]   write (or verify) THIRD_PARTY_LICENSES.md with cargo-about\n  \
upstream check [--offline] [--local] [--online] [--engine-dir <dir>]\n                       \
verify upstream/pins.toml; --local proves the patched clones, --online replays the patches\n                       \
onto a fresh checkout of each upstream tag\n  \
upstream vendor --registry-src <dir> --out <dir> [--engine-dir <dir>]\n                       \
write <out>/<crate>: the crates.io package of each patched crate plus its ledger patches\n  \
patched [--scratch <dir>] [--engine-dir <dir>] <cargo args...>\n                       \
run one cargo command against the patched upstream crates (vendored under\n                       \
<repo>/.claude/tmp/engine-patched), restore Cargo.lock, exit with cargo's status\n  \
fixtures check|tighten [--engine-dir <dir>]\n                       \
the committed binaries under engine/ stay within xtask/fixtures-budget.txt;\n                       \
tighten lowers the budget to today's total";

/// A parsed command line.
#[derive(Debug, PartialEq, Eq)]
enum Task {
    Help,
    Licences {
        check: bool,
    },
    UpstreamCheck {
        modes: upstream::Modes,
        engine: Option<PathBuf>,
    },
    UpstreamVendor {
        registry_src: PathBuf,
        out: PathBuf,
        engine: Option<PathBuf>,
    },
    Patched(patched::Request),
    Fixtures(fixtures::Request),
    Kernels(kernels::Command),
}

/// Parses the arguments after the program name; `Err` carries the message to print.
fn parse(args: &[String]) -> Result<Task, String> {
    match args
        .iter()
        .map(String::as_str)
        .collect::<Vec<_>>()
        .as_slice()
    {
        ["-h" | "--help"] => Ok(Task::Help),
        ["licences"] => Ok(Task::Licences { check: false }),
        ["licences", "--check"] => Ok(Task::Licences { check: true }),
        ["upstream", "check", rest @ ..] => parse_upstream(rest),
        ["upstream", "vendor", rest @ ..] => parse_vendor(rest),
        ["patched", rest @ ..] => patched::parse(rest)
            .map(Task::Patched)
            .map_err(|message| format!("{message}\n{USAGE}")),
        ["fixtures", rest @ ..] => fixtures::parse(rest)
            .map(Task::Fixtures)
            .map_err(|message| format!("{message}\n{USAGE}")),
        ["kernels", rest @ ..] => kernels::parse(rest)
            .map(Task::Kernels)
            .map_err(|message| format!("{message}\n{USAGE}\n{}", kernels::USAGE)),
        other => Err(format!("unknown arguments {other:?}\n{USAGE}")),
    }
}

fn parse_upstream(flags: &[&str]) -> Result<Task, String> {
    let mut modes = upstream::Modes {
        local: false,
        online: false,
    };
    let mut engine = None;
    let mut rest = flags.iter();
    while let Some(flag) = rest.next() {
        match *flag {
            "--offline" => {}
            "--local" => modes.local = true,
            "--online" => modes.online = true,
            "--engine-dir" => match rest.next() {
                Some(dir) => engine = Some(PathBuf::from(dir)),
                None => return Err(format!("--engine-dir needs a directory\n{USAGE}")),
            },
            other => return Err(format!("unknown flag {other}\n{USAGE}")),
        }
    }
    Ok(Task::UpstreamCheck { modes, engine })
}

fn parse_vendor(flags: &[&str]) -> Result<Task, String> {
    let (mut registry_src, mut out, mut engine) = (None, None, None);
    let mut rest = flags.iter();
    while let Some(flag) = rest.next() {
        let slot = match *flag {
            "--registry-src" => &mut registry_src,
            "--out" => &mut out,
            "--engine-dir" => &mut engine,
            other => return Err(format!("unknown flag {other}\n{USAGE}")),
        };
        match rest.next() {
            Some(dir) => *slot = Some(PathBuf::from(dir)),
            None => return Err(format!("{flag} needs a directory\n{USAGE}")),
        }
    }
    match (registry_src, out) {
        (Some(registry_src), Some(out)) => Ok(Task::UpstreamVendor {
            registry_src,
            out,
            engine,
        }),
        _ => Err(format!(
            "upstream vendor needs --registry-src and --out\n{USAGE}"
        )),
    }
}

/// The engine workspace root: the parent of this crate's manifest directory.
fn workspace_root() -> PathBuf {
    let manifest = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    manifest.parent().map_or(manifest.clone(), PathBuf::from)
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let task = match parse(&args) {
        Ok(task) => task,
        Err(message) => {
            eprintln!("{message}");
            return ExitCode::from(2);
        }
    };
    match task {
        Task::Help => {
            println!("{USAGE}\n{}", kernels::USAGE);
            ExitCode::SUCCESS
        }
        Task::Licences { check } => match licences::run(&workspace_root(), check) {
            Ok(()) => ExitCode::SUCCESS,
            Err(error) => {
                eprintln!("xtask licences: {error}");
                ExitCode::FAILURE
            }
        },
        Task::UpstreamCheck { modes, engine } => {
            let root = engine.unwrap_or_else(workspace_root);
            match upstream::run(&root, modes) {
                Ok(()) => {
                    println!("upstream pins: ok");
                    ExitCode::SUCCESS
                }
                Err(error) => {
                    eprintln!("xtask upstream: {error}");
                    ExitCode::FAILURE
                }
            }
        }
        Task::UpstreamVendor {
            registry_src,
            out,
            engine,
        } => {
            let root = engine.unwrap_or_else(workspace_root);
            match upstream::vendor(&root, &registry_src, &out) {
                Ok(crates) => {
                    for name in crates {
                        println!("{name}\t{}", out.join(&name).display());
                    }
                    ExitCode::SUCCESS
                }
                Err(error) => {
                    eprintln!("xtask upstream vendor: {error}");
                    ExitCode::FAILURE
                }
            }
        }
        Task::Patched(request) => match patched::run(&request, &workspace_root()) {
            Ok(status) => ExitCode::from(status),
            Err(error) => {
                eprintln!("xtask patched: {error}");
                ExitCode::FAILURE
            }
        },
        Task::Fixtures(request) => match fixtures::run(&request, &workspace_root()) {
            Ok(line) => {
                println!("{line}");
                ExitCode::SUCCESS
            }
            Err(error) => {
                eprintln!("xtask fixtures: {error}");
                ExitCode::FAILURE
            }
        },
        Task::Kernels(command) => match kernels::run(&command, &workspace_root()) {
            Ok(()) => ExitCode::SUCCESS,
            Err(error) => {
                eprintln!("xtask kernels: {error}");
                ExitCode::FAILURE
            }
        },
    }
}

#[cfg(test)]
mod tests {
    use super::{Task, parse};

    fn args(list: &[&str]) -> Vec<String> {
        list.iter().map(|s| (*s).to_owned()).collect()
    }

    #[test]
    fn licences_and_its_check_flag_parse() {
        assert_eq!(
            parse(&args(&["licences"])),
            Ok(Task::Licences { check: false })
        );
        assert_eq!(
            parse(&args(&["licences", "--check"])),
            Ok(Task::Licences { check: true })
        );
    }

    #[test]
    fn anything_else_is_rejected_with_the_usage() {
        let message = parse(&args(&["licences", "--force"])).unwrap_err();
        assert!(message.contains("usage: cargo xtask"));
        assert!(parse(&args(&[])).is_err());
    }
}
