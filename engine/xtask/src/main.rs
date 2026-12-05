//! `cargo xtask <task>`: repository chores for the engine workspace.
//!
//! Each lane adds its own task (proto generation, kernel checks, the upstream pin checker) as a
//! module; this entry point only parses the command line and dispatches.

#![forbid(unsafe_code)]

mod kernels;
mod licences;
mod upstream;

use std::path::PathBuf;
use std::process::ExitCode;

const USAGE: &str = "usage: cargo xtask <task>\n\n\
tasks:\n  licences [--check]   write (or verify) THIRD_PARTY_LICENSES.md with cargo-about\n  \
upstream check [--offline] [--local] [--online] [--engine-dir <dir>]\n                       \
verify upstream/pins.toml; --local proves the patched clones, --online replays the patches\n                       \
onto a fresh checkout of each upstream tag";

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
