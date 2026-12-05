//! `cargo xtask kernels` end to end on a fixture tree, with stand-ins for the two tools the
//! builder image provides (`tests/common`). Everything else is the real thing: the real
//! `ot-engine` project declaration, cudakit-build's build and check, the manifest, the generated
//! embed module and the feature gate. No GPU, CUDA toolkit or nightly is involved.

#![cfg(unix)]

mod common;

use common::{Fixture, kernel_source, stderr};

const MANIFEST: &str = r#"[[area]]
project = "ot-engine"
name = "topk"
state = "source-only"
entry_points = ["topk_chunks", "topk_merge"]
"#;

const ENTRIES: &[&str] = &["topk_chunks", "topk_merge"];

/// A source-only `topk` area; the server's default features are `server_default`.
fn engine(server_default: &[&str]) -> Fixture {
    let fixture = Fixture::new("ot_engine_kernels.ptx");
    let default = server_default
        .iter()
        .map(|feature| format!("\"{feature}\""))
        .collect::<Vec<_>>()
        .join(", ");
    fixture.write(
        "Cargo.toml",
        "[workspace]\nresolver = \"3\"\nmembers = [\"crates/ot-engine-gpu\", \"crates/ot-engine-server\"]\n",
    );
    fixture.write(
        "crates/ot-engine-gpu/Cargo.toml",
        "[package]\nname = \"ot-engine-gpu\"\nversion = \"0.0.0\"\nedition = \"2024\"\n\n[features]\nkernels = [\"kernels-sm75\"]\nkernels-sm75 = []\n",
    );
    fixture.write("crates/ot-engine-gpu/src/lib.rs", "");
    fixture.write(
        "crates/ot-engine-server/Cargo.toml",
        &format!("[package]\nname = \"ot-engine-server\"\nversion = \"0.0.0\"\nedition = \"2024\"\n\n[dependencies]\not-engine-gpu = {{ path = \"../ot-engine-gpu\" }}\n\n[features]\ndefault = [{default}]\nkernels = [\"ot-engine-gpu/kernels\"]\n"),
    );
    fixture.write("crates/ot-engine-server/src/lib.rs", "");
    fixture.write("kernels/manifest.toml", MANIFEST);
    fixture.write(
        "kernels/ot-engine-kernels/Cargo.toml",
        "[package]\nname = \"ot-engine-kernels\"\nversion = \"0.0.0\"\nedition = \"2024\"\n\n[workspace]\n\n[features]\ntopk = []\n",
    );
    fixture.write("kernels/ot-engine-kernels/Cargo.lock", "version = 4\n");
    fixture.write("kernels/ot-engine-kernels/src/lib.rs", "pub mod topk;\n");
    fixture.write(
        "kernels/ot-engine-kernels/src/topk.rs",
        &kernel_source(ENTRIES),
    );
    fixture.write("crates/ot-ptx-sm75/Cargo.toml", "");
    let out = fixture.xtask(&["kernels", "embeds", "--project", "ot-engine"]);
    assert!(out.status.success(), "{}", stderr(&out));
    fixture
}

/// `kernels build` with a canned PTX module exporting `entries`.
fn build(fixture: &Fixture, entries: &[&str]) -> std::process::Output {
    fixture.canned("topk", "sm_75", entries);
    fixture.xtask(&["kernels", "build", "--project", "ot-engine"])
}

#[test]
fn a_source_only_project_with_kernels_off_passes() {
    let fixture = engine(&[]);
    let out = fixture.xtask(&["kernels", "check", "--project", "ot-engine"]);
    assert!(out.status.success(), "{}", stderr(&out));
}

#[test]
fn source_only_with_kernels_enabled_fails() {
    let fixture = engine(&["kernels"]);
    let out = fixture.xtask(&["kernels", "check", "--project", "ot-engine"]);
    assert!(!out.status.success());
    let message = stderr(&out);
    assert!(
        message.contains("a default build of ot-engine-server turns on ot-engine-gpu/kernels")
            && message.contains("source-only area"),
        "{message}"
    );
}

#[test]
fn a_built_area_passes_and_a_planted_hash_mismatch_fails() {
    let fixture = engine(&[]);
    let out = build(&fixture, ENTRIES);
    assert!(out.status.success(), "{}", stderr(&out));
    let manifest = fixture.read("kernels/manifest.toml");
    assert!(manifest.contains("state = \"built\""), "{manifest}");
    let embeds = fixture.read("crates/ot-engine-gpu/src/embedded.rs");
    assert!(embeds.contains("\"ptx/topk.sm75\""), "{embeds}");
    // Once built, kernels may be on: the gate only guards source-only projects.
    assert!(
        fixture
            .xtask(&["kernels", "check", "--project", "ot-engine"])
            .status
            .success()
    );

    let file = fixture.path("crates/ot-ptx-sm75/ptx/topk.sm75.ptx");
    let mut text = std::fs::read_to_string(&file).unwrap();
    text.push_str("// edited by hand\n");
    std::fs::write(&file, text).unwrap();
    let out = fixture.xtask(&["kernels", "check", "--project", "ot-engine"]);
    assert!(!out.status.success());
    let message = stderr(&out);
    assert!(
        message.contains("topk.sm75.ptx does not match its manifest"),
        "{message}"
    );
}

#[test]
fn a_missing_entry_point_fails() {
    let fixture = engine(&[]);
    let out = build(&fixture, &["topk_chunks"]);
    assert!(!out.status.success());
    let message = stderr(&out);
    assert!(
        message.contains("topk.sm75.ptx lacks entry point `topk_merge`"),
        "{message}"
    );
}

#[test]
fn a_listed_entry_point_missing_from_the_source_fails() {
    let fixture = engine(&[]);
    fixture.write(
        "kernels/ot-engine-kernels/src/topk.rs",
        &kernel_source(&["topk_chunks", "topk_merged"]),
    );
    let out = fixture.xtask(&["kernels", "check", "--project", "ot-engine"]);
    assert!(!out.status.success());
    let message = stderr(&out);
    assert!(
        message.contains("kernel source lacks entry point `topk_merge`"),
        "{message}"
    );
}

#[test]
fn a_stale_embed_module_fails() {
    let fixture = engine(&[]);
    fixture.write("crates/ot-engine-gpu/src/embedded.rs", "// edited\n");
    let out = fixture.xtask(&["kernels", "check", "--project", "ot-engine"]);
    assert!(!out.status.success());
    assert!(
        stderr(&out).contains("embedded.rs is missing or stale"),
        "{}",
        stderr(&out)
    );
}
