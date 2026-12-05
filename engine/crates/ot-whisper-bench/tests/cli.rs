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
    // Kernels are listed as they land, so count the file's own `[kernels.*]` tables.
    let listed = std::fs::read_to_string(file)?
        .lines()
        .filter(|line| line.starts_with("[kernels."))
        .count();
    assert!(listed > 0, "the committed file lists no kernel");
    assert!(
        text(&out.stdout).contains(&format!("kernels: {listed}")),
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

#[test]
fn export_whisper_writes_a_manifest_for_the_synthetic_model()
-> Result<(), Box<dyn std::error::Error>> {
    let model = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../ot-whisper/tests/fixtures/synth/model"
    );
    let out = tempfile::tempdir()?;
    let out_dir = out.path().to_string_lossy().into_owned();
    let args = [
        "export-whisper",
        "--model-dir",
        model,
        "--out",
        &out_dir,
        "--license",
        "NOASSERTION",
        "--repository",
        "opentranscribe/synthetic-whisper",
        "--revision",
        "fixture",
    ];
    let done = run(&args)?;
    assert!(done.status.success(), "{}", text(&done.stderr));
    assert!(
        text(&done.stdout).contains("exported 75 tensors"),
        "{}",
        text(&done.stdout)
    );
    let manifest = std::fs::read_to_string(out.path().join("manifest.json"))?;
    assert!(manifest.contains("\"dtype\": \"f16\""), "{manifest}");
    Ok(())
}

#[test]
fn export_whisper_outside_a_hub_cache_needs_the_source() -> Result<(), std::io::Error> {
    let model = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../ot-whisper/tests/fixtures/synth/model"
    );
    let out = tempfile::tempdir()?;
    let out_dir = out.path().to_string_lossy().into_owned();
    let done = run(&[
        "export-whisper",
        "--model-dir",
        model,
        "--out",
        &out_dir,
        "--license",
        "MIT",
    ])?;
    assert_eq!(done.status.code(), Some(1));
    assert!(
        text(&done.stderr).contains("pass it explicitly"),
        "{}",
        text(&done.stderr)
    );
    Ok(())
}
