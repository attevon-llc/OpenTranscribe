//! `ot-engine config ...` end to end, through the built binary. No GPU, no stack.

#![expect(
    clippy::unwrap_used,
    reason = "test helpers; a failed unwrap is a failed test"
)]

use std::path::{Path, PathBuf};
use std::process::{Command, Output};

fn engine(args: &[&str]) -> Output {
    Command::new(env!("CARGO_BIN_EXE_ot-engine"))
        .args(args)
        .env_clear()
        .output()
        .unwrap()
}

fn text(bytes: &[u8]) -> String {
    String::from_utf8_lossy(bytes).into_owned()
}

fn profile(name: &str) -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../config/profiles")
        .join(format!("{name}.toml"))
}

fn write(dir: &tempfile::TempDir, name: &str, body: &str) -> PathBuf {
    let path = dir.path().join(name);
    std::fs::write(&path, body).unwrap();
    path
}

/// A file that leaves a value pending checks, and the report names the row it waits for.
#[test]
fn check_accepts_a_file_with_pending_values_and_lists_them() {
    let dir = tempfile::tempdir().unwrap();
    let file = write(&dir, "pending.toml", "[gpu]\nkernel_tier = \"sm86\"\n");
    let out = engine(&["config", "check", file.to_str().unwrap()]);
    assert_eq!(out.status.code(), Some(0), "{}", text(&out.stderr));
    let stdout = text(&out.stdout);
    assert!(stdout.starts_with("ok: profile (unnamed)"), "{stdout}");
    assert!(
        stdout.contains("pending M0 row S1: models.speakrs-community1.vram.weights_mb"),
        "{stdout}"
    );
    assert!(
        stdout.contains("pending M0 row GPU-BUDGET: gpu.vram_budget_mb"),
        "{stdout}"
    );
}

/// Every shipped profile checks with nothing pending, so the engine starts on it as shipped; a
/// profile for a card the project has not measured reports its derived values provisional.
#[test]
fn every_shipped_profile_checks_with_nothing_pending_and_names_its_provisional_values() {
    for name in [
        "a6000-48g",
        "l4-24g",
        "a10g-24g",
        "t4-16g",
        "cpu",
        "rtx3080ti-12g",
    ] {
        let out = engine(&[
            "config",
            "check",
            "--deny-pending",
            profile(name).to_str().unwrap(),
        ]);
        assert_eq!(out.status.code(), Some(0), "{name}: {}", text(&out.stderr));
        let stdout = text(&out.stdout);
        assert!(!stdout.contains("pending"), "{name}: {stdout}");
        let provisional =
            stdout.contains("provisional (derived, not measured): decode.concurrency");
        assert_eq!(provisional, name != "rtx3080ti-12g", "{name}: {stdout}");
    }
}

#[test]
fn the_measured_3080ti_profile_lists_nothing_pending_and_fits_its_budget() {
    let out = engine(&[
        "config",
        "check",
        profile("rtx3080ti-12g").to_str().unwrap(),
    ]);
    assert_eq!(out.status.code(), Some(0), "{}", text(&out.stderr));
    let stdout = text(&out.stdout);
    assert!(!stdout.contains("pending"), "{stdout}");
    assert!(
        stdout.contains("vram budget: 6967 of 11908 MB committed, 9819 MB with the lazy Whisper"),
        "{stdout}"
    );
}

/// A budget the pinned models (with the live diarizer's own copy of speakrs) and the live reserve
/// (60 MB) fit, but not the lazy Whisper even at its smallest lane (1545 + 559 = 2104 MB):
/// 6967 + 2104 = 9071 MB.
#[test]
fn check_rejects_a_budget_the_lazy_whisper_can_never_load_under() {
    let dir = tempfile::tempdir().unwrap();
    let body = std::fs::read_to_string(profile("rtx3080ti-12g"))
        .unwrap()
        .replace("vram_budget_mb = 11908", "vram_budget_mb = 9060");
    let out = engine(&[
        "config",
        "check",
        write(&dir, "six-gb.toml", &body).to_str().unwrap(),
    ]);
    assert_eq!(out.status.code(), Some(2), "{}", text(&out.stdout));
    let stderr = text(&out.stderr);
    assert!(stderr.contains("could never load"), "{stderr}");
    assert!(stderr.contains("9071"), "{stderr}");
    let fits = body.replace("vram_budget_mb = 9060", "vram_budget_mb = 9071");
    let out = engine(&[
        "config",
        "check",
        write(&dir, "fits.toml", &fits).to_str().unwrap(),
    ]);
    assert_eq!(out.status.code(), Some(0), "{}", text(&out.stderr));
}

#[test]
fn check_rejects_an_unknown_key_with_exit_2_and_the_key_path() {
    let dir = tempfile::tempdir().unwrap();
    let file = write(&dir, "bad.toml", "[gpu]\nheadroom_mbb = 5\n");
    let out = engine(&["config", "check", file.to_str().unwrap()]);
    assert_eq!(out.status.code(), Some(2));
    let stderr = text(&out.stderr);
    assert!(stderr.contains("gpu.headroom_mbb"), "{stderr}");
    assert!(stderr.contains("bad.toml"), "{stderr}");
}

#[test]
fn check_rejects_a_card_key_that_names_no_card() {
    let dir = tempfile::tempdir().unwrap();
    for (body, key) in [
        ("[gpu]\ndeclared = \"the big one\"\n", "gpu.declared"),
        (
            "[gpu]\nforbidden = [\"0\", \"03:00.7\"]\n",
            "gpu.forbidden[1]",
        ),
    ] {
        let file = write(&dir, "card.toml", body);
        let out = engine(&["config", "check", file.to_str().unwrap()]);
        assert_eq!(out.status.code(), Some(2), "{body}");
        assert!(text(&out.stderr).contains(key), "{}", text(&out.stderr));
    }
}

#[test]
fn check_accepts_card_keys_written_as_pci_bus_ids_and_uuids() {
    let dir = tempfile::tempdir().unwrap();
    let body = "[gpu]\ndeclared = \"00000000:04:00.0\"\n\
                forbidden = [\"00000000:03:00.0\", \"GPU-2ca96ee7-c611-0ddb-8797-36b18f42f6d5\"]\n";
    let out = engine(&[
        "config",
        "check",
        write(&dir, "card.toml", body).to_str().unwrap(),
    ]);
    assert_eq!(out.status.code(), Some(0), "{}", text(&out.stderr));
}

#[test]
fn check_rejects_an_over_budget_file() {
    let dir = tempfile::tempdir().unwrap();
    let body = "[gpu]\nvram_budget_mb = 10\nheadroom_mb = 20\nreserved_external_mb = 0\n\
                [models.speakrs-community1.vram]\nweights_mb = 0\nworkspace_mb = 0\n";
    let out = engine(&[
        "config",
        "check",
        write(&dir, "big.toml", body).to_str().unwrap(),
    ]);
    assert_eq!(out.status.code(), Some(2));
    assert!(text(&out.stderr).contains("over budget"));
}

#[test]
fn deny_pending_turns_a_pending_value_into_exit_3() {
    let dir = tempfile::tempdir().unwrap();
    let file = write(&dir, "pending.toml", "[gpu]\nkernel_tier = \"sm86\"\n");
    let out = engine(&["config", "check", "--deny-pending", file.to_str().unwrap()]);
    assert_eq!(out.status.code(), Some(3));
}

#[test]
fn a_missing_file_is_exit_2() {
    assert_eq!(
        engine(&["config", "check", "/nonexistent.toml"])
            .status
            .code(),
        Some(2)
    );
}

#[test]
fn print_effective_round_trips_through_check() {
    let printed = engine(&["config", "print", "--effective"]);
    assert_eq!(printed.status.code(), Some(0), "{}", text(&printed.stderr));
    let dir = tempfile::tempdir().unwrap();
    let file = write(&dir, "effective.toml", &text(&printed.stdout));
    let checked = engine(&["config", "check", file.to_str().unwrap()]);
    assert_eq!(checked.status.code(), Some(0), "{}", text(&checked.stderr));
    // The printed config is the effective one, so checking it reproduces the same identity.
    let again = engine(&["config", "print", "--effective"]);
    assert_eq!(printed.stdout, again.stdout);
    let sha = text(&checked.stdout)
        .split("sha256 ")
        .nth(1)
        .unwrap()
        .lines()
        .next()
        .unwrap()
        .to_owned();
    assert_eq!(sha.len(), 64);
}

#[test]
fn print_effective_honours_the_card_and_the_environment() {
    let out = Command::new(env!("CARGO_BIN_EXE_ot-engine"))
        .args([
            "config",
            "print",
            "--effective",
            "--gpu-name",
            "NVIDIA GeForce RTX 3080 Ti",
            "--gpu-total-mb",
            "12288",
            "--gpu-compute-capability",
            "8.6",
            "--gpu-sm-count",
            "80",
        ])
        .env_clear()
        .env("OT_ENGINE__SHUTDOWN__DRAIN_S", "12")
        .output()
        .unwrap();
    let stdout = text(&out.stdout);
    assert!(stdout.contains("profile = \"rtx3080ti-12g\""), "{stdout}");
    assert!(stdout.contains("drain_s = 12"), "{stdout}");
}

/// A card no shipped profile names (an RTX 4090) gets the profile derived from its memory, SM
/// count and compute capability, and `config print` shows it.
#[test]
fn print_effective_derives_a_profile_for_a_card_without_one() {
    let out = engine(&[
        "config",
        "print",
        "--effective",
        "--gpu-name",
        "NVIDIA GeForce RTX 4090",
        "--gpu-total-mb",
        "24564",
        "--gpu-compute-capability",
        "8.9",
        "--gpu-sm-count",
        "128",
    ]);
    let stdout = text(&out.stdout);
    assert_eq!(out.status.code(), Some(0), "{}", text(&out.stderr));
    assert!(
        stdout.contains("profile = \"derived-sm89-24564mib-128sm\""),
        "{stdout}"
    );
    assert!(stdout.contains("kernel_tier = \"sm89\""), "{stdout}");
}

/// `--opened-card` resolves `gpu.profile = "auto"` against the card the process opens, as
/// `serve` does, so a running engine prints the profile it serves with; it names no card itself,
/// so it cannot be combined with `--gpu-name`. (Reading a real card is not done here: no GPU.)
#[test]
fn print_effective_takes_the_opened_card_or_a_named_one_not_both() {
    let out = engine(&[
        "config",
        "print",
        "--effective",
        "--opened-card",
        "--gpu-name",
        "NVIDIA GeForce RTX 3080 Ti",
        "--gpu-total-mb",
        "12288",
        "--gpu-compute-capability",
        "8.6",
        "--gpu-sm-count",
        "80",
    ]);
    assert_eq!(out.status.code(), Some(2));
    let stderr = text(&out.stderr);
    assert!(stderr.contains("cannot be used with"), "{stderr}");
}

#[test]
fn no_arguments_still_prints_the_version() {
    assert!(text(&engine(&[]).stdout).starts_with("ot-engine "));
}

#[test]
fn the_sweep_file_and_the_measured_3080ti_profile_pass_deny_pending() {
    let sweep = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../config/operator.sweep.toml");
    let ok = engine(&["config", "check", "--deny-pending", sweep.to_str().unwrap()]);
    assert_eq!(ok.status.code(), Some(0), "{}", text(&ok.stderr));
    let measured = engine(&[
        "config",
        "check",
        "--deny-pending",
        profile("rtx3080ti-12g").to_str().unwrap(),
    ]);
    assert_eq!(
        measured.status.code(),
        Some(0),
        "{}",
        text(&measured.stderr)
    );
}

/// A file over a derived profile that sets one of its derived keys: `config check` names the
/// file for that key instead of calling it provisional, and still lists the others.
#[test]
fn check_names_the_operator_file_for_a_derived_key_it_sets() {
    let dir = tempfile::tempdir().unwrap();
    let file = write(
        &dir,
        "sweep.toml",
        "[gpu]\nprofile = \"a6000-48g\"\nvram_budget_mb = 17000\n",
    );
    let out = engine(&["config", "check", file.to_str().unwrap()]);
    assert_eq!(out.status.code(), Some(0), "{}", text(&out.stderr));
    let stdout = text(&out.stdout);
    assert!(
        stdout.contains(&format!(
            "derived, set by the operator file {}: gpu.vram_budget_mb",
            file.display()
        )),
        "{stdout}"
    );
    assert!(
        !stdout.contains("provisional (derived, not measured): gpu.vram_budget_mb"),
        "{stdout}"
    );
    assert!(
        stdout.contains("provisional (derived, not measured): decode.concurrency"),
        "{stdout}"
    );
}
