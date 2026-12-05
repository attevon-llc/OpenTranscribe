//! A project whose built and source-only areas coexist: the real `whisper` declaration on a
//! fixture tree, built area by area with the stand-in tools of `tests/common`. `check` must pass
//! at every state, whatever happens to the source-only areas, and refuse an edited built area.

#![cfg(unix)]

mod common;

use std::process::Output;

use common::{Fixture, kernel_source, stderr};

/// Each area's entry points; the four last areas have none yet.
const AREAS: &[(&str, &[&str])] = &[
    ("wenc", &["wenc_im2col1", "wenc_layernorm"]),
    ("wgelu", &["wgelu_erf"]),
    ("wattn", &["wattn_enc_flash_f16"]),
    ("wdec", &[]),
    ("wsearch", &[]),
    ("walign", &[]),
    ("wmel", &[]),
];

fn entries(area: &str) -> &'static [&'static str] {
    AREAS
        .iter()
        .find(|(name, _)| *name == area)
        .map_or(&[], |(_, entries)| entries)
}

/// Every area source-only, with sources for the three that have kernels and a `wdec` module
/// without any, and no kernel feature on.
fn whisper() -> Fixture {
    let fixture = Fixture::new("ot_whisper_kernels.ptx");
    fixture.write(
        "Cargo.toml",
        "[workspace]\nresolver = \"3\"\nmembers = [\"crates/ot-whisper\"]\n",
    );
    fixture.write(
        "crates/ot-whisper/Cargo.toml",
        "[package]\nname = \"ot-whisper\"\nversion = \"0.0.0\"\nedition = \"2024\"\n\n[features]\nkernels = [\"kernels-sm75\", \"kernels-sm80\"]\nkernels-sm75 = []\nkernels-sm80 = [\"kernels-sm75\"]\n",
    );
    fixture.write("crates/ot-whisper/src/lib.rs", "");
    let mut manifest = String::new();
    let mut lib = String::from("pub mod common;\n");
    let mut features = String::new();
    for (area, entries) in AREAS {
        let list: Vec<String> = entries.iter().map(|entry| format!("\"{entry}\"")).collect();
        manifest.push_str(&format!(
            "[[area]]\nproject = \"whisper\"\nname = \"{area}\"\nstate = \"source-only\"\nentry_points = [{}]\n\n",
            list.join(", ")
        ));
        lib.push_str(&format!("#[cfg(feature = \"{area}\")]\npub mod {area};\n"));
        features.push_str(&format!("{area} = []\n"));
    }
    fixture.write("kernels/manifest.toml", &manifest);
    let kernels = "kernels/ot-whisper-kernels";
    fixture.write(
        &format!("{kernels}/Cargo.toml"),
        &format!("[package]\nname = \"ot-whisper-kernels\"\nversion = \"0.0.0\"\nedition = \"2024\"\n\n[workspace]\n\n[features]\nsm80 = []\n{features}"),
    );
    fixture.write(&format!("{kernels}/Cargo.lock"), "version = 4\n");
    fixture.write(&format!("{kernels}/src/lib.rs"), &lib);
    fixture.write(
        &format!("{kernels}/src/common.rs"),
        "pub const WARP: u32 = 32;\n",
    );
    for area in ["wenc", "wgelu"] {
        fixture.write(
            &format!("{kernels}/src/{area}.rs"),
            &kernel_source(entries(area)),
        );
    }
    fixture.write(&format!("{kernels}/src/wattn.rs"), "mod flash;\n");
    fixture.write(
        &format!("{kernels}/src/wattn/flash.rs"),
        &kernel_source(entries("wattn")),
    );
    fixture.write(
        &format!("{kernels}/src/wdec.rs"),
        "// decoder: no kernels yet\n",
    );
    for tier in ["sm75", "sm80"] {
        fixture.write(&format!("crates/ot-whisper-ptx-{tier}/Cargo.toml"), "");
    }
    for (area, entries) in AREAS.iter().filter(|(_, entries)| !entries.is_empty()) {
        fixture.canned(area, "sm_75", entries);
    }
    fixture.canned("wattn", "sm_80", entries("wattn"));
    let out = fixture.xtask(&["kernels", "embeds", "--project", "whisper"]);
    assert!(out.status.success(), "{}", stderr(&out));
    fixture
}

fn run(fixture: &Fixture, args: &[&str]) -> Output {
    let mut full = vec!["kernels"];
    full.extend_from_slice(args);
    full.extend_from_slice(&["--project", "whisper"]);
    fixture.xtask(&full)
}

fn passes(fixture: &Fixture, args: &[&str]) {
    let out = run(fixture, args);
    assert!(out.status.success(), "kernels {args:?}: {}", stderr(&out));
}

#[test]
fn built_and_source_only_areas_coexist_through_another_build() {
    let fixture = whisper();
    passes(&fixture, &["build", "wenc", "wgelu"]);
    passes(&fixture, &["check"]);
    passes(&fixture, &["check", "--rebuild"]);
    let sm75 = fixture.read("crates/ot-whisper-ptx-sm75/src/lib.rs");
    assert!(sm75.contains("\"wenc.sm75.ptx\""), "{sm75}");
    assert!(
        !sm75.contains("\"wattn."),
        "a source-only area is embedded: {sm75}"
    );
    assert!(
        !fixture
            .path("kernels/manifests/whisper/wattn.manifest")
            .exists(),
        "a source-only area was built"
    );

    // Source-only areas are in flux: editing one, or a module without kernels, stales nothing.
    let flash = "kernels/ot-whisper-kernels/src/wattn/flash.rs";
    fixture.write(flash, &format!("{}// tuned\n", fixture.read(flash)));
    fixture.write(
        "kernels/ot-whisper-kernels/src/wdec.rs",
        "// decoder: in flux\n",
    );
    passes(&fixture, &["check"]);

    passes(&fixture, &["build", "wattn"]);
    passes(&fixture, &["check", "--rebuild"]);
    let manifest = fixture.read("kernels/manifest.toml");
    assert_eq!(
        manifest.matches("state = \"built\"").count(),
        3,
        "{manifest}"
    );
    let sm80 = fixture.read("crates/ot-whisper-ptx-sm80/src/lib.rs");
    assert!(sm80.contains("\"wattn.sm80.ptx\""), "{sm80}");
    assert!(!sm80.contains("\"wenc."), "{sm80}");
    let embeds = fixture.read("crates/ot-whisper/src/kernels/embedded.rs");
    assert!(embeds.contains("\"ptx/wattn.sm80\""), "{embeds}");
    assert!(
        embeds.contains("pub(crate) const fn wdec() -> AreaPtx {\n    AreaPtx::EMPTY\n}"),
        "{embeds}"
    );
}

#[test]
fn an_edited_source_in_a_built_area_is_refused() {
    let fixture = whisper();
    passes(&fixture, &["build", "wenc", "wgelu"]);
    let wenc = "kernels/ot-whisper-kernels/src/wenc.rs";
    fixture.write(wenc, &format!("{}// edited\n", fixture.read(wenc)));
    let out = run(&fixture, &["check"]);
    assert!(!out.status.success(), "an edited built area passed check");
    let message = stderr(&out);
    assert!(
        message.contains("wenc: kernel sources or build pins changed since wenc.sm75.ptx"),
        "{message}"
    );
    assert!(!message.contains("wgelu.sm75"), "{message}");
}
