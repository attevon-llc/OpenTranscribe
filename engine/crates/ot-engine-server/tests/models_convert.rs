//! `ot-engine models convert`: a pulled PyTorch pickle written as the manifest's pinned
//! safetensors, from candle's pickle reader. The oracle is `safetensors.torch.save_file` over a
//! `torch.load(weights_only=True)` state dict (`scripts/model_parity/make_pickle_fixtures.py`):
//! the Rust bytes must equal it. No GPU, no stack, no network.

#![expect(
    clippy::unwrap_used,
    reason = "test helpers; a failed unwrap is a failed test"
)]

use std::path::Path;
use std::process::{Command, Output};

use ot_engine_server::models::convert;
use ot_engine_server::models::manifest::{EMBEDDED, Manifest};
use ot_engine_server::models::provision::{self, State};
use sha2::{Digest, Sha256};

const REVISION: &str = "0123456789abcdef0123456789abcdef01234567";
const TINY: &[u8] = include_bytes!("fixtures/pickle/tiny.bin");
const EXPECTED: &[u8] = include_bytes!("fixtures/pickle/tiny.safetensors");
const HOSTILE: &[u8] = include_bytes!("fixtures/pickle/hostile.bin");
/// What `hostile.bin`'s pickle would create if anything unpickled it.
const PAYLOAD_PATH: &str = "/tmp/ot-engine-pickle-must-never-run";

fn sha(bytes: &[u8]) -> String {
    ot_engine_server::models::hex(&Sha256::digest(bytes))
}

/// A one-source set converting `source` to `model.safetensors`, pinned to `output`.
fn manifest(source: &[u8], output: &[u8]) -> Manifest {
    Manifest::parse(&format!(
        "schema = 1\n[sets.fixture]\nrepository = \"acme/models\"\nrevision = \"{REVISION}\"\n\
         dir = \"fixture\"\nlicense = \"Apache-2.0\"\ngated = false\n\
         [[sets.fixture.files]]\nname = \"pytorch_model.bin\"\nsize = {}\nsha256 = \"{}\"\n\
         [[sets.fixture.converted]]\nname = \"model.safetensors\"\nfrom = [\"pytorch_model.bin\"]\n\
         kind = \"pickle-to-safetensors\"\nsize = {}\nsha256 = \"{}\"\n",
        source.len(),
        sha(source),
        output.len(),
        sha(output)
    ))
    .unwrap()
}

/// The set directory under `root`, with the pulled pickle placed in it.
fn place(root: &Path, source: &[u8]) -> std::path::PathBuf {
    let dir = root.join("fixture").join(REVISION);
    std::fs::create_dir_all(&dir).unwrap();
    std::fs::write(dir.join("pytorch_model.bin"), source).unwrap();
    dir
}

#[test]
fn a_pickle_becomes_the_oracles_exact_safetensors_and_verifies() {
    let root = tempfile::tempdir().unwrap();
    let dir = place(root.path(), TINY);
    let manifest = manifest(TINY, EXPECTED);
    assert_eq!(
        provision::evaluate(root.path(), &manifest, "fixture").state,
        State::Unverified
    );

    let done = convert::convert_set(root.path(), &manifest, "fixture").unwrap();
    assert_eq!(done.len(), 1);
    assert!(!done[0].already);
    assert_eq!(
        std::fs::read(dir.join("model.safetensors")).unwrap(),
        EXPECTED,
        "the Rust bytes are the oracle's bytes"
    );
    assert!(!dir.join("model.safetensors.partial").exists());
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = std::fs::metadata(dir.join("model.safetensors"))
            .unwrap()
            .permissions()
            .mode();
        assert_eq!(mode & 0o777, 0o644, "readable like the pulled files");
    }
    provision::verify(root.path(), &manifest, "fixture").unwrap();

    let again = convert::convert_set(root.path(), &manifest, "fixture").unwrap();
    assert!(again[0].already, "a pinned output is kept, not rewritten");
}

#[test]
fn a_source_that_is_not_its_pin_is_never_opened() {
    let root = tempfile::tempdir().unwrap();
    let dir = place(root.path(), HOSTILE);
    let manifest = manifest(TINY, EXPECTED);
    let err = convert::convert_set(root.path(), &manifest, "fixture")
        .unwrap_err()
        .to_string();
    assert!(
        err.contains("pytorch_model.bin") && err.contains("not opened"),
        "{err}"
    );
    assert!(!dir.join("model.safetensors").exists());
    assert!(!dir.join("model.safetensors.partial").exists());
    assert!(!Path::new(PAYLOAD_PATH).exists());

    let missing = tempfile::tempdir().unwrap();
    let err = convert::convert_set(missing.path(), &manifest, "fixture")
        .unwrap_err()
        .to_string();
    assert!(err.contains("models pull --set fixture"), "{err}");
}

#[test]
fn an_output_that_is_not_the_pinned_bytes_is_refused_and_leaves_nothing() {
    let root = tempfile::tempdir().unwrap();
    let dir = place(root.path(), TINY);
    let manifest = manifest(TINY, b"what another library would have written");
    let err = convert::convert_set(root.path(), &manifest, "fixture")
        .unwrap_err()
        .to_string();
    assert!(
        err.contains("the manifest pins") && err.contains("nothing was moved into place"),
        "{err}"
    );
    assert!(!dir.join("model.safetensors").exists());
    assert!(!dir.join("model.safetensors.partial").exists());
}

/// The pickle is pinned (so it passes the hash gate) and would call `os.mkdir` under CPython:
/// the reader treats it as data, finds no tensors, and runs nothing.
#[test]
fn a_pickle_that_would_run_code_is_read_as_data_and_runs_nothing() {
    assert!(
        !Path::new(PAYLOAD_PATH).exists(),
        "{PAYLOAD_PATH} is left over from a run that executed the pickle"
    );
    let root = tempfile::tempdir().unwrap();
    let dir = place(root.path(), HOSTILE);
    let manifest = manifest(HOSTILE, EXPECTED);
    let err = convert::convert_set(root.path(), &manifest, "fixture")
        .unwrap_err()
        .to_string();
    assert!(err.contains("convert:"), "{err}");
    assert!(!dir.join("model.safetensors").exists());
    assert!(!dir.join("model.safetensors.partial").exists());
    assert!(!Path::new(PAYLOAD_PATH).exists(), "the pickle was executed");
}

#[test]
fn the_cli_converts_and_names_the_step_when_it_has_not_run() {
    let root = tempfile::tempdir().unwrap();
    let dir = place(root.path(), TINY);
    let manifest_path = root.path().join("manifest.toml");
    std::fs::write(
        &manifest_path,
        toml::to_string(&manifest(TINY, EXPECTED)).unwrap(),
    )
    .unwrap();
    let run = |sub: &str| -> Output {
        Command::new(env!("CARGO_BIN_EXE_ot-engine"))
            .args(["models", sub, "--set", "fixture", "--models-dir"])
            .arg(root.path())
            .arg("--manifest")
            .arg(&manifest_path)
            .env_clear()
            .output()
            .unwrap()
    };
    let text = |b: &[u8]| String::from_utf8_lossy(b).into_owned();

    let verify = run("verify");
    assert_eq!(verify.status.code(), Some(1));
    assert!(
        text(&verify.stderr).contains("ot-engine models convert --set fixture"),
        "{}",
        text(&verify.stderr)
    );

    let converted = run("convert");
    assert!(converted.status.success(), "{}", text(&converted.stderr));
    assert!(text(&converted.stdout).contains("model.safetensors: converted"));
    assert_eq!(
        std::fs::read(dir.join("model.safetensors")).unwrap(),
        EXPECTED
    );
    let again = run("convert");
    assert!(text(&again.stdout).contains("already converted"));
    assert!(run("verify").status.success());
}

/// The shipped GLiNER-PII entry is the conversion the project mirror built
/// (`convert_for_mirror.py convert gliner-pii`: torch 2.11.0, safetensors 0.8.0), and the Rust
/// conversion reproduced those bytes on the real 664 MB pickle (RF-PROV), so one pin serves both.
#[test]
fn the_shipped_manifest_pins_the_mirrors_gliner_conversion() {
    let manifest = Manifest::embedded().unwrap();
    let gliner = manifest.set("gliner-pii").unwrap();
    let [converted] = gliner.converted.as_slice() else {
        panic!("one converted file")
    };
    assert_eq!(converted.name, "model.safetensors");
    assert_eq!(converted.from, ["pytorch_model.bin"]);
    assert_eq!(converted.kind, "pickle-to-safetensors");
    assert_eq!(converted.size, 664_113_304);
    assert_eq!(
        converted.sha256,
        "fb7c68d5e0e61d637a468f84a12267388e82a12ff0e6a055139e0d9d4b82f6e4"
    );
}

#[test]
fn an_unknown_conversion_kind_is_a_manifest_error() {
    let text = EMBEDDED.replace("pickle-to-safetensors", "pickle-to-gguf");
    let err = Manifest::parse(&text).unwrap_err().to_string();
    assert!(err.contains("unknown kind `pickle-to-gguf`"), "{err}");
}

/// The 110M set converts its `.nemo` and stays optional until its licence is accepted.
#[test]
fn the_110m_set_converts_its_nemo_checkpoint_and_is_optional_until_accepted() {
    let manifest = Manifest::embedded().unwrap();
    let set = manifest.set("parakeet-tdt-ctc-110m").unwrap();
    let kinds: Vec<(&str, &str)> = set
        .converted
        .iter()
        .map(|c| (c.name.as_str(), c.kind.as_str()))
        .collect();
    assert_eq!(
        kinds,
        [
            ("vocab.txt", "nemo-tdt-vocab"),
            ("model.safetensors", "nemo-tdt-weights")
        ]
    );
    assert!(
        set.converted
            .iter()
            .all(|c| c.from == ["parakeet-tdt_ctc-110m.nemo"])
    );
    // optional: a default install leaves it out (`models list`) until it is asked for
    let acceptance = set.acceptance.as_ref().expect("the card is the licence");
    assert_eq!(acceptance.licence_id, "cc-by-4.0");
    assert_eq!(acceptance.file, "README.md");
    assert!(set.acceptance_token().is_some());
}

/// Each streaming set (English, and the multilingual one) converts its own `.nemo` into the two
/// files scriptrs reads, and needs its own licence accepted, read from its model card.
#[test]
fn each_streaming_set_converts_its_nemo_checkpoint_and_needs_its_own_acceptance() {
    let manifest = Manifest::embedded().unwrap();
    for (name, nemo, licence_id) in [
        (
            "nemotron-speech-streaming-en-0_6b",
            "nemotron-speech-streaming-en-0.6b.nemo",
            "nvidia-open-model-license",
        ),
        (
            "nemotron-3_5-asr-streaming-0_6b",
            "nemotron-3.5-asr-streaming-0.6b.nemo",
            "openmdw-1.1",
        ),
    ] {
        let set = manifest.set(name).unwrap();
        let kinds: Vec<(&str, &str)> = set
            .converted
            .iter()
            .map(|c| (c.name.as_str(), c.kind.as_str()))
            .collect();
        assert_eq!(
            kinds,
            [
                ("vocab.txt", "nemo-streaming-vocab"),
                ("model.safetensors", "nemo-streaming-weights")
            ],
            "{name}"
        );
        assert!(set.converted.iter().all(|c| c.from == [nemo]), "{name}");
        let acceptance = set
            .acceptance
            .as_ref()
            .expect("the model is under its own licence");
        assert_eq!(acceptance.licence_id, licence_id);
        assert_eq!(acceptance.file, "README.md");
    }
}
