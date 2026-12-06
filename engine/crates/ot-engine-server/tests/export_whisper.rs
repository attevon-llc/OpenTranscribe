//! `ot-engine models export-whisper`: a pulled Whisper set converted into the native layout,
//! and refused when a source file is not the pinned bytes. The set is the synthetic Whisper of
//! `ot-whisper`'s fixtures; the shipped manifest's turbo set is checked against the engine
//! config. No GPU, no network.

#![cfg(feature = "native-whisper")]
#![expect(
    clippy::unwrap_used,
    reason = "test helpers; a failed unwrap is a failed test"
)]

use std::path::{Path, PathBuf};
use std::process::Command;

use ot_engine_server::models::export::{NATIVE_DIR, TOKENIZER, native_dir};
use ot_engine_server::models::manifest::Manifest;
use ot_whisper::weights::ModelWeights;
use sha2::{Digest, Sha256};

const REVISION: &str = "0123456789abcdef0123456789abcdef01234567";
const FILES: [&str; 4] = [
    "config.json",
    "generation_config.json",
    "tokenizer.json",
    "model.safetensors",
];

fn synth() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../ot-whisper/tests/fixtures/synth/model")
}

/// A models root holding the synthetic set as `pull` lays it out, and its locked manifest.
fn pulled() -> (tempfile::TempDir, PathBuf) {
    let root = tempfile::tempdir().unwrap();
    let dir = root.path().join("whisper-hf").join(REVISION);
    std::fs::create_dir_all(&dir).unwrap();
    let mut manifest = format!(
        "schema = 1\n[sets.synth-native]\nrepository = \"opentranscribe/synthetic-whisper\"\n\
         revision = \"{REVISION}\"\ndir = \"whisper-hf\"\nlicense = \"NOASSERTION\"\n\
         gated = false\n"
    );
    for name in FILES {
        let body = std::fs::read(synth().join(name)).unwrap();
        std::fs::write(dir.join(name), &body).unwrap();
        let sha = ot_engine_server::models::hex(&Sha256::digest(&body));
        manifest.push_str(&format!(
            "[[sets.synth-native.files]]\nname = \"{name}\"\nsize = {}\nsha256 = \"{sha}\"\n",
            body.len()
        ));
    }
    let path = root.path().join("manifest.toml");
    std::fs::write(&path, manifest).unwrap();
    (root, path)
}

fn export(root: &Path, manifest: &Path) -> std::process::Output {
    Command::new(env!("CARGO_BIN_EXE_ot-engine"))
        .args([
            "models",
            "export-whisper",
            "--model",
            "synth",
            "--models-dir",
        ])
        .arg(root)
        .arg("--manifest")
        .arg(manifest)
        .env_clear()
        .output()
        .unwrap()
}

#[test]
fn a_verified_set_is_exported_into_the_native_layout() {
    let (root, manifest) = pulled();
    let out = export(root.path(), &manifest);
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    let dir = native_dir(root.path(), "synth", REVISION);
    let weights = ModelWeights::open(&dir).unwrap();
    let source = &weights.manifest().source;
    assert_eq!(source.repository, "opentranscribe/synthetic-whisper");
    assert_eq!(source.revision, REVISION);
    assert_eq!(
        std::fs::read(dir.join(TOKENIZER)).unwrap(),
        std::fs::read(synth().join(TOKENIZER)).unwrap()
    );
}

#[test]
fn a_source_that_differs_from_its_pin_is_refused_and_nothing_is_written() {
    let (root, manifest) = pulled();
    let tokenizer = root
        .path()
        .join("whisper-hf")
        .join(REVISION)
        .join(TOKENIZER);
    let mut body = std::fs::read(&tokenizer).unwrap();
    body[10] ^= 1;
    std::fs::write(&tokenizer, body).unwrap();
    let out = export(root.path(), &manifest);
    assert_eq!(out.status.code(), Some(1));
    let err = String::from_utf8_lossy(&out.stderr);
    assert!(
        err.contains("tokenizer.json") && err.contains("sha256"),
        "{err}"
    );
    assert!(!root.path().join(NATIVE_DIR).exists());
}

#[test]
fn the_shipped_turbo_set_is_the_one_the_engine_config_serves() {
    let m = Manifest::embedded().unwrap();
    let set = m.set("whisper-large-v3-turbo-native").unwrap();
    assert_eq!(set.repository, "openai/whisper-large-v3-turbo");
    assert!(set.is_locked() && !set.gated);
    let mut names: Vec<&str> = set.files.iter().map(|f| f.name.as_str()).collect();
    names.sort_unstable();
    let mut want = FILES.to_vec();
    want.sort_unstable();
    assert_eq!(names, want);
    let loaded =
        ot_engine_config::check_file(&tempfile::NamedTempFile::new().unwrap().into_temp_path())
            .unwrap();
    let dir = PathBuf::from(&loaded.config.models.whisper_large_v3_turbo.native.dir);
    assert_eq!(
        dir,
        native_dir(
            Path::new("/models/engine"),
            "whisper-large-v3-turbo",
            &set.revision
        )
    );
}
