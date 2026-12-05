//! The bench binary's offline subcommands run without a GPU.

use std::process::{Command, Output};

fn run(args: &[&str]) -> Result<Output, std::io::Error> {
    Command::new(env!("CARGO_BIN_EXE_ot-whisper-bench"))
        .args(args)
        .output()
}

fn text(bytes: &[u8]) -> String {
    String::from_utf8_lossy(bytes).into_owned()
}

#[test]
fn tolerances_accepts_the_committed_file() -> Result<(), std::io::Error> {
    let file = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../ot-whisper/tests/kernel_tolerances.toml"
    );
    let out = run(&["tolerances", file])?;
    assert!(out.status.success(), "{}", text(&out.stderr));
    assert!(
        text(&out.stdout).contains("kernels: 0"),
        "{}",
        text(&out.stdout)
    );
    Ok(())
}

#[test]
fn tolerances_refuses_a_loose_kernel_without_a_reason() -> Result<(), std::io::Error> {
    let dir = tempfile::tempdir()?;
    let file = dir.path().join("t.toml");
    std::fs::write(
        &file,
        "[classes.exact]\nmax_ulp = 0\n[kernels.k]\nclass = \"exact\"\nmax_ulp = 1\n",
    )?;
    let out = run(&["tolerances", &file.to_string_lossy()])?;
    assert_eq!(out.status.code(), Some(1));
    assert!(
        text(&out.stderr).contains("loosens its class"),
        "{}",
        text(&out.stderr)
    );
    Ok(())
}

#[test]
fn tolerances_reports_a_missing_file() -> Result<(), std::io::Error> {
    let out = run(&["tolerances", "/nonexistent/kernel_tolerances.toml"])?;
    assert_eq!(out.status.code(), Some(1));
    Ok(())
}

#[test]
fn help_lists_the_subcommand() -> Result<(), std::io::Error> {
    let out = run(&["--help"])?;
    assert!(out.status.success());
    assert!(text(&out.stdout).contains("tolerances"));
    Ok(())
}
