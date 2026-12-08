//! `ot-engine models export-whisper`: a pulled Whisper set converted into the native layout,
//! and refused when a source file is not the pinned bytes. The set is the synthetic Whisper of
//! `ot-whisper`'s fixtures; the shipped manifest's turbo set is checked against the engine
//! config. No GPU, no network.

#![cfg(feature = "whisper-cpu")]
#![expect(
    clippy::unwrap_used,
    reason = "test helpers; a failed unwrap is a failed test"
)]

use std::path::{Path, PathBuf};
use std::process::Command;

use ot_engine_config::NativeWeights;
use ot_engine_server::models::export::{
    NATIVE_DIR, TOKENIZER, native_dir, provisioned_dtypes, served_dir,
};
use ot_engine_server::models::manifest::Manifest;
use ot_whisper::manifest::WeightDtype;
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
    export_as(root, manifest, &[])
}

fn export_as(root: &Path, manifest: &Path, extra: &[&str]) -> std::process::Output {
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
        .args(extra)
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
    let dir = native_dir(root.path(), "synth", REVISION, WeightDtype::F16);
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
fn an_i8_export_is_written_beside_the_f16_one() {
    let (root, manifest) = pulled();
    for extra in [&[][..], &["--dtype", "i8"][..]] {
        let out = export_as(root.path(), &manifest, extra);
        assert!(
            out.status.success(),
            "{extra:?}: {}",
            String::from_utf8_lossy(&out.stderr)
        );
    }
    let models = root.path().join(NATIVE_DIR).join("synth");
    assert_eq!(
        native_dir(root.path(), "synth", REVISION, WeightDtype::I8),
        models.join(format!("{REVISION}-i8"))
    );
    let f16 = ModelWeights::open(&models.join(REVISION)).unwrap();
    let i8 = ModelWeights::open(&models.join(format!("{REVISION}-i8"))).unwrap();
    assert_eq!(f16.manifest().dtype, WeightDtype::F16);
    assert_eq!(i8.manifest().dtype, WeightDtype::I8);
    assert_eq!(i8.manifest().source, f16.manifest().source);
    assert!(
        i8.manifest()
            .tensors
            .keys()
            .any(|name| name.ends_with(".qscale"))
    );
    assert_eq!(
        std::fs::read(models.join(format!("{REVISION}-i8")).join(TOKENIZER)).unwrap(),
        std::fs::read(synth().join(TOKENIZER)).unwrap()
    );
}

#[test]
fn a_dtype_a_deployment_does_not_serve_is_refused_and_nothing_is_written() {
    let (root, manifest) = pulled();
    let out = export_as(root.path(), &manifest, &["--dtype", "f32"]);
    assert_eq!(out.status.code(), Some(2));
    let err = String::from_utf8_lossy(&out.stderr);
    assert!(err.contains("f16") && err.contains("i8"), "{err}");
    assert!(!root.path().join(NATIVE_DIR).exists());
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
            &set.revision,
            WeightDtype::F16
        )
    );
}

#[test]
fn provisioning_writes_the_fp16_export_and_the_int8_one_only_when_i8_is_the_default() {
    assert_eq!(provisioned_dtypes(NativeWeights::F16), [WeightDtype::F16]);
    assert_eq!(
        provisioned_dtypes(NativeWeights::I8),
        [WeightDtype::F16, WeightDtype::I8]
    );
}

#[test]
fn export_without_a_dtype_writes_what_the_built_in_weights_serve() {
    let (root, manifest) = pulled();
    let out = export(root.path(), &manifest);
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    let default = ot_engine_config::built_in()
        .unwrap()
        .models
        .whisper_large_v3_turbo
        .native
        .weights;
    for dtype in [WeightDtype::F16, WeightDtype::I8] {
        let dir = native_dir(root.path(), "synth", REVISION, dtype);
        assert_eq!(
            dir.exists(),
            provisioned_dtypes(default).contains(&dtype),
            "{dtype:?} export at {}",
            dir.display()
        );
    }
}

#[test]
fn the_weights_setting_alone_picks_the_served_export() {
    let (root, manifest) = pulled();
    let f16 = native_dir(root.path(), "synth", REVISION, WeightDtype::F16);
    let i8 = native_dir(root.path(), "synth", REVISION, WeightDtype::I8);
    let out = export(root.path(), &manifest);
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    if !i8.exists() {
        // The FP16 export alone: "i8" names the missing export and the command that writes it.
        let err = served_dir(&f16, NativeWeights::I8).unwrap_err();
        assert!(err.contains("--dtype i8"), "{err}");
        let out = export_as(root.path(), &manifest, &["--dtype", "i8"]);
        assert!(
            out.status.success(),
            "{}",
            String::from_utf8_lossy(&out.stderr)
        );
    }
    // The default `dir` names the FP16 export; the setting picks it or the INT8 one beside it.
    assert_eq!(served_dir(&f16, NativeWeights::F16).unwrap(), f16);
    assert_eq!(served_dir(&f16, NativeWeights::I8).unwrap(), i8);
    // A `dir` naming the INT8 export is served as it is, and refused for "f16".
    assert_eq!(served_dir(&i8, NativeWeights::I8).unwrap(), i8);
    let err = served_dir(&i8, NativeWeights::F16).unwrap_err();
    assert!(err.contains("I8"), "{err}");
}
