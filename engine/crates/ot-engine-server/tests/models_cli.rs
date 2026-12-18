//! `ot-engine models`: the manifest against the pinned speakrs crate, `verify` and its four
//! states, `lock`, and `pull` against a local server. No GPU, no stack, no real network.

#![expect(
    clippy::unwrap_used,
    reason = "test helpers; a failed unwrap is a failed test"
)]

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::process::{Command, Output};
use std::sync::Arc;

use ot_engine_server::models::manifest::{EMBEDDED, Manifest};
use ot_engine_server::models::provision::{self, MARKER, State};
use sha2::{Digest, Sha256};

fn engine(args: &[&str], env: &[(&str, &str)]) -> Output {
    Command::new(env!("CARGO_BIN_EXE_ot-engine"))
        .args(args)
        .env_clear()
        .envs(env.iter().copied())
        .output()
        .unwrap()
}

fn text(bytes: &[u8]) -> String {
    String::from_utf8_lossy(bytes).into_owned()
}

fn sha(bytes: &[u8]) -> String {
    ot_engine_server::models::hex(&Sha256::digest(bytes))
}

const REVISION: &str = "0123456789abcdef0123456789abcdef01234567";

/// A manifest for a two-file set; locked when `lock` is true.
fn fixture_manifest(files: &BTreeMap<&str, &[u8]>, lock: bool) -> String {
    let mut out = format!(
        "schema = 1\n[sets.fixture]\nrepository = \"acme/models\"\nrevision = \"{REVISION}\"\n\
         dir = \"fixture\"\nlicense = \"CC-BY-4.0\"\ngated = false\n"
    );
    for (name, body) in files {
        let (size, hash) = if lock {
            (body.len(), sha(body))
        } else {
            (0, String::new())
        };
        out.push_str(&format!(
            "[[sets.fixture.files]]\nname = \"{name}\"\nsize = {size}\nsha256 = \"{hash}\"\n"
        ));
    }
    out
}

fn files() -> BTreeMap<&'static str, &'static [u8]> {
    BTreeMap::from([("a.bin", &b"alpha"[..]), ("b.bin", &b"bravo-bravo"[..])])
}

fn place(root: &Path, files: &BTreeMap<&str, &[u8]>) {
    let dir = root.join("fixture").join(REVISION);
    std::fs::create_dir_all(&dir).unwrap();
    for (name, body) in files {
        std::fs::write(dir.join(name), body).unwrap();
    }
}

// ---- the shipped manifest against the pinned crate -------------------------------------

#[test]
fn the_manifest_pins_the_repository_revision_and_files_the_speakrs_crate_loads() {
    let m = Manifest::embedded().unwrap();
    let diar = m.set("diar").unwrap();
    assert_eq!(diar.repository, speakrs::models::MODEL_REPOSITORY);
    assert_eq!(diar.revision, speakrs::models::MODEL_REVISION);
    // The native modes (cpu, cuda, cuda-fast) share one catalog arm in speakrs 0.8.1
    // (src/models.rs, `catalog_assets`), so the cpu list is the cuda list.
    let mut want = speakrs::models::required_model_files(speakrs::ExecutionMode::Cpu);
    let mut have: Vec<String> = diar.files.iter().map(|f| f.name.clone()).collect();
    want.sort();
    have.sort();
    assert_eq!(have, want);
}

/// The Text model sets named by their id in the parity manifest.
const TEXT_SETS: [&str; 6] = [
    "toxicity-en",
    "toxicity-multi",
    "gliner-pii",
    "rerank-en",
    "rerank-multi",
    "embed-minilm-l6",
];

#[test]
fn the_text_sets_pin_the_repository_revision_and_licence_the_parity_manifest_records() {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../../docs/results/benchmark-corpus/model_parity_sets.json");
    let parity: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
    let models = parity["models"].as_array().unwrap();
    let m = Manifest::embedded().unwrap();
    for id in TEXT_SETS {
        let set = m.set(id).unwrap();
        let model = models.iter().find(|x| x["id"] == id).unwrap();
        assert_eq!(set.repository, model["repo"].as_str().unwrap(), "{id}");
        assert_eq!(set.revision, model["revision"].as_str().unwrap(), "{id}");
        assert_eq!(set.license, model["licence"].as_str().unwrap(), "{id}");
        assert_eq!(set.dir, id);
        assert!(!set.gated, "{id}");
        // Locked from a pull of the pinned revision: `pull` checks what it downloads.
        assert!(set.is_locked(), "{id}");
    }
}

/// The Parakeet sets: the repository and revision scriptrs 0.5.1 pins for its native
/// weights (`src/models/hub.rs`, NATIVE_V2_SOURCE / NATIVE_V3_SOURCE), the files it loads, and the
/// Hub's own sha256 of each (the LFS object id for the weights).
#[test]
fn the_manifest_pins_both_parakeet_sets_locked_to_the_catalog_repository() {
    let m = Manifest::embedded().unwrap();
    let docs = ot_engine_asr::Descriptors::embedded().unwrap();
    for (engine_id, revision, files) in [
        (
            "parakeet-tdt-0_6b-v3",
            "01ffcdb65d1e0087f4f12bbe87f5413f9b429626",
            ["model.safetensors", "parakeet_vocab.json"],
        ),
        (
            "parakeet-tdt-0_6b-v2",
            "ff259a9006fcd3fe19077ec5b76165c7703a7245",
            ["model.safetensors", "vocab.txt"],
        ),
    ] {
        let set = m.set(engine_id).unwrap();
        assert_eq!(
            set.repository,
            docs.by_engine_id(engine_id).unwrap().repo_id
        );
        assert_eq!(set.revision, revision);
        assert_eq!(set.license, "CC-BY-4.0");
        assert!(!set.gated);
        let names: Vec<&str> = set.files.iter().map(|f| f.name.as_str()).collect();
        assert_eq!(names, files);
        for f in &set.files {
            assert_eq!(f.sha256.len(), 64, "{engine_id}/{} is not locked", f.name);
            assert!(f.size > 0, "{engine_id}/{} has no size", f.name);
        }
    }
}

/// The Silero VAD the engine runs before Whisper is provisioned like every other model: the
/// set `vad` fetches the file faster-whisper 1.2.1 ships, pinned to the hash the VAD checks at
/// load, into the directory `vad.model` names.
#[test]
fn the_vad_set_pins_the_file_the_vad_checks_where_the_config_reads_it() {
    let m = Manifest::embedded().unwrap();
    let set = m.set("vad").unwrap();
    assert_eq!(set.repository, "SYSTRAN/faster-whisper");
    assert_eq!(set.license, "MIT");
    assert!(!set.gated);
    let [file] = set.files.as_slice() else {
        panic!("the vad set holds one file");
    };
    assert_eq!(file.name, "silero_vad_v6.onnx");
    assert_eq!(file.sha256, ot_engine_vad::silero::SILERO_V6_SHA256);
    assert!(file.size > 0);
    assert!(
        file.url
            .as_deref()
            .is_some_and(|u| u.contains(&set.revision) && u.ends_with("/silero_vad_v6.onnx")),
        "{:?}",
        file.url
    );
    let defaults = std::fs::read_to_string(
        Path::new(env!("CARGO_MANIFEST_DIR")).join("../../config/defaults.toml"),
    )
    .unwrap();
    let table: toml::Table = defaults.parse().unwrap();
    let model = table["vad"]["model"].as_str().unwrap();
    assert_eq!(
        model,
        format!("/models/engine/{}/{}/{}", set.dir, set.revision, file.name)
    );
}

/// `models list` names every set of the manifest that needs no licence acceptance, one per line,
/// so provisioning (scripts/ops/download-models.sh) pulls and verifies each without keeping its own
/// list; `models list --gated` names the others (the streaming sets), each with its acceptance
/// token, and a default install never pulls them.
#[test]
fn list_names_every_ungated_set_and_list_gated_the_others() {
    let out = engine(&["models", "list"], &[]);
    assert_eq!(out.status.code(), Some(0), "{}", text(&out.stderr));
    let listed: Vec<String> = text(&out.stdout).lines().map(str::to_owned).collect();
    let m = Manifest::embedded().unwrap();
    let (gated, names): (Vec<_>, Vec<_>) = m
        .sets
        .iter()
        .partition(|(_, set)| set.acceptance_token().is_some());
    let names: Vec<String> = names
        .into_iter()
        .filter(|(_, set)| !set.optional)
        .map(|(n, _)| n.clone())
        .collect();
    assert_eq!(listed, names);
    let root = tempfile::tempdir().unwrap();
    let out = Command::new(env!("CARGO_BIN_EXE_ot-engine"))
        .args(["models", "list", "--gated", "--models-dir"])
        .arg(root.path())
        .env_clear()
        .output()
        .unwrap();
    assert_eq!(out.status.code(), Some(0), "{}", text(&out.stderr));
    let gated_listed: Vec<String> = text(&out.stdout)
        .lines()
        .map(|l| l.split('\t').next().unwrap_or_default().to_owned())
        .collect();
    let gated: Vec<String> = gated.into_iter().map(|(n, _)| n.clone()).collect();
    assert_eq!(gated_listed, gated);
    for set in [
        "nemotron-speech-streaming-en-0_6b",
        "nemotron-3_5-asr-streaming-0_6b",
        "parakeet-tdt-ctc-110m",
        "whisper-crisperwhisper-native",
    ] {
        assert!(gated.iter().any(|g| g == set), "{set} is gated");
    }
    assert!(!listed.iter().any(|l| l == "parakeet-tdt-ctc-110m"));
    for set in [
        "diar",
        "gender",
        "align-en",
        "vad",
        "whisper-large-v3-turbo-native",
        "parakeet-tdt-0_6b-v3",
    ] {
        assert!(listed.iter().any(|l| l == set), "{set} not listed");
    }
}

/// A set marked `optional` is a model the catalog does not offer yet (the light Whisper tier until
/// its measurement): a default install must not pull it, `models list --optional` names it so an
/// operator can ask for it, and `--gated` (the licensed sets) never lists it.
#[test]
fn list_optional_names_the_sets_a_default_install_leaves_out() {
    let m = Manifest::embedded().unwrap();
    let optional: Vec<String> = m
        .sets
        .iter()
        .filter(|(_, set)| set.optional)
        .map(|(n, _)| n.clone())
        .collect();
    for set in [
        "whisper-tiny-native",
        "whisper-tiny.en-native",
        "whisper-base-native",
        "whisper-base.en-native",
        "whisper-small-native",
        "whisper-small.en-native",
        "whisper-distil-large-v3-native",
        "whisper-medium-native",
        "whisper-medium.en-native",
        "whisper-large-v3-native",
        "whisper-large-v2-native",
        "whisper-large-v1-native",
        "whisper-distil-large-v3.5-native",
        "whisper-distil-large-v2-native",
        "whisper-distil-medium.en-native",
        "whisper-distil-small.en-native",
    ] {
        assert!(optional.iter().any(|o| o == set), "{set} is not optional");
    }
    let out = engine(&["models", "list", "--optional"], &[]);
    assert_eq!(out.status.code(), Some(0), "{}", text(&out.stderr));
    let listed: Vec<String> = text(&out.stdout).lines().map(str::to_owned).collect();
    assert_eq!(listed, optional);
    let default = text(&engine(&["models", "list"], &[]).stdout);
    assert!(
        !default.lines().any(|l| optional.iter().any(|o| o == l)),
        "{default}"
    );
    let both = engine(&["models", "list", "--optional", "--gated"], &[]);
    assert_eq!(both.status.code(), Some(2), "the two lists are exclusive");
}

#[test]
fn a_set_that_is_both_optional_and_licensed_is_refused() {
    let licensed = EMBEDDED
        .replacen(
            "[sets.parakeet-tdt-ctc-110m]\n",
            "[sets.parakeet-tdt-ctc-110m]\noptional = true\n",
            1,
        )
        .to_owned();
    assert_ne!(licensed, EMBEDDED, "the replaced table must exist");
    let err = Manifest::parse(&licensed).unwrap_err().to_string();
    assert!(err.contains("already optional"), "{err}");
}

#[test]
fn a_wrong_revision_in_the_manifest_is_caught_by_the_comparison() {
    let text = EMBEDDED.replacen(speakrs::models::MODEL_REVISION, &"0".repeat(40), 1);
    let m = Manifest::parse(&text).unwrap();
    assert_ne!(
        m.set("diar").unwrap().revision,
        speakrs::models::MODEL_REVISION
    );
}

#[test]
fn the_default_models_directory_is_where_pull_puts_the_set() {
    let m = Manifest::embedded().unwrap();
    let diar = m.set("diar").unwrap();
    let loaded = ot_engine_config::load(&ot_engine_config::LoadInputs {
        operator_file: None,
        env: &ot_engine_config::MapEnv::default(),
        gpu: None,
    })
    .unwrap();
    let want = diar.path_under(Path::new("/models/engine"));
    assert_eq!(
        PathBuf::from(&loaded.config.models.speakrs_community1.dir),
        want
    );
    let gender = m.set("gender").unwrap();
    assert_eq!(
        PathBuf::from(&loaded.config.models.gender.dir),
        gender.path_under(Path::new("/models/engine"))
    );
    let align_en = m.set("align-en").unwrap();
    assert_eq!(
        PathBuf::from(&loaded.config.models.align.en.dir),
        align_en.path_under(Path::new("/models/engine"))
    );
}

#[test]
fn only_the_models_command_and_an_admin_install_can_open_a_download() {
    let src = Path::new(env!("CARGO_MANIFEST_DIR")).join("src");
    let mut stack = vec![src.clone()];
    let mut offenders = Vec::new();
    while let Some(dir) = stack.pop() {
        for entry in std::fs::read_dir(dir).unwrap() {
            let path = entry.unwrap().path();
            if path.is_dir() {
                stack.push(path);
                continue;
            }
            let rel = path
                .strip_prefix(&src)
                .unwrap()
                .to_string_lossy()
                .into_owned();
            let body = std::fs::read_to_string(&path).unwrap();
            let uses = body.contains("models::pull") || body.contains("pull::pull");
            // The CLI's `pull`, and an install an administrator starts from the admin surface.
            let allowed = ["models_cli.rs", "models/mod.rs", "models/install.rs"];
            if uses && !allowed.contains(&rel.as_str()) {
                offenders.push(rel);
            }
        }
    }
    assert!(
        offenders.is_empty(),
        "{offenders:?} reach the download path"
    );
}

// ---- verify and the four states ----------------------------------------------------------

#[test]
fn verify_passes_on_a_fixture_set_and_the_marker_reads_verified() {
    let root = tempfile::tempdir().unwrap();
    place(root.path(), &files());
    let manifest = Manifest::parse(&fixture_manifest(&files(), true)).unwrap();

    assert_eq!(
        provision::evaluate(root.path(), &manifest, "fixture").state,
        State::Unverified
    );
    provision::verify(root.path(), &manifest, "fixture").unwrap();
    assert!(root.path().join(MARKER).is_file());
    let status = provision::evaluate(root.path(), &manifest, "fixture");
    assert_eq!(status.state, State::Verified, "{}", status.reason);
}

#[test]
fn verify_fails_on_one_flipped_byte_and_names_the_file() {
    let root = tempfile::tempdir().unwrap();
    place(root.path(), &files());
    let manifest = Manifest::parse(&fixture_manifest(&files(), true)).unwrap();
    let victim = root.path().join("fixture").join(REVISION).join("b.bin");
    let mut bytes = std::fs::read(&victim).unwrap();
    bytes[3] ^= 0x01;
    std::fs::write(&victim, bytes).unwrap();

    let err = provision::verify(root.path(), &manifest, "fixture")
        .unwrap_err()
        .to_string();
    assert!(err.contains("b.bin") && err.contains("sha256"), "{err}");
    assert!(
        !root.path().join(MARKER).exists(),
        "no marker for a failed verify"
    );
}

#[test]
fn a_changed_manifest_reads_stale_and_a_removed_file_reads_failed() {
    let root = tempfile::tempdir().unwrap();
    place(root.path(), &files());
    let manifest = Manifest::parse(&fixture_manifest(&files(), true)).unwrap();
    provision::verify(root.path(), &manifest, "fixture").unwrap();

    let mut other = files();
    other.insert("b.bin", b"a different body");
    let changed = Manifest::parse(&fixture_manifest(&other, true)).unwrap();
    let stale = provision::evaluate(root.path(), &changed, "fixture");
    assert_eq!(stale.state, State::Stale);
    assert!(stale.reason.contains("models pull"), "{}", stale.reason);

    std::fs::remove_file(root.path().join("fixture").join(REVISION).join("a.bin")).unwrap();
    let failed = provision::evaluate(root.path(), &manifest, "fixture");
    assert_eq!(failed.state, State::Failed);
    assert!(failed.reason.contains("a.bin"), "{}", failed.reason);
}

/// A set whose runtime file is made at provisioning: `verify` and the serve-time read
/// both refuse the set until the converted file is there with its pinned hash, and name the
/// conversion command, not `pull` (which never downloads it).
#[test]
fn a_converted_file_is_verified_like_a_pulled_one_and_names_the_conversion() {
    let root = tempfile::tempdir().unwrap();
    place(root.path(), &files());
    let converted = b"the converted weights";
    let text = format!(
        "{}[[sets.fixture.converted]]\nname = \"model.safetensors\"\nfrom = [\"a.bin\"]\n\
         kind = \"pickle-to-safetensors\"\nsize = {}\nsha256 = \"{}\"\n",
        fixture_manifest(&files(), true),
        converted.len(),
        sha(converted)
    );
    let manifest = Manifest::parse(&text).unwrap();
    let plain = Manifest::parse(&fixture_manifest(&files(), true)).unwrap();
    assert_ne!(
        manifest.set("fixture").unwrap().digest(),
        plain.set("fixture").unwrap().digest(),
        "a converted pin is part of what a marker vouches for"
    );

    let err = provision::verify(root.path(), &manifest, "fixture")
        .unwrap_err()
        .to_string();
    assert!(
        err.contains("model.safetensors") && err.contains("ot-engine models convert --set fixture"),
        "{err}"
    );
    let target = root
        .path()
        .join("fixture")
        .join(REVISION)
        .join("model.safetensors");
    std::fs::write(&target, b"what another torch wrote").unwrap();
    let err = provision::verify(root.path(), &manifest, "fixture")
        .unwrap_err()
        .to_string();
    assert!(err.contains("the manifest pins"), "{err}");

    std::fs::write(&target, converted).unwrap();
    provision::verify(root.path(), &manifest, "fixture").unwrap();
    assert_eq!(
        provision::evaluate(root.path(), &manifest, "fixture").state,
        State::Verified
    );
    std::fs::remove_file(&target).unwrap();
    let failed = provision::evaluate(root.path(), &manifest, "fixture");
    assert_eq!(failed.state, State::Failed);
    assert!(
        failed.reason.contains("ot-engine models convert"),
        "{}",
        failed.reason
    );

    let bad = text.replace("from = [\"a.bin\"]", "from = [\"c.bin\"]");
    let err = Manifest::parse(&bad).unwrap_err().to_string();
    assert!(err.contains("made from files of the set"), "{err}");
}

#[test]
fn an_unlocked_set_fails_closed_and_names_the_lock_command() {
    let root = tempfile::tempdir().unwrap();
    place(root.path(), &files());
    let manifest = Manifest::parse(&fixture_manifest(&files(), false)).unwrap();
    let err = provision::verify(root.path(), &manifest, "fixture")
        .unwrap_err()
        .to_string();
    assert!(err.contains("models lock --set fixture"), "{err}");
    assert_eq!(
        provision::evaluate(root.path(), &manifest, "fixture").state,
        State::Unverified
    );
}

/// Every shipped set is pinned by size and sha256, so `pull` checks what it downloads and
/// `verify` can pass; an empty models root reads as missing files, not as an unlocked set.
#[test]
fn every_shipped_set_is_locked_and_verify_names_the_missing_files() {
    let shipped = Manifest::parse(EMBEDDED).unwrap();
    for (name, set) in &shipped.sets {
        assert!(set.is_locked(), "set `{name}` is not locked");
        assert!(set.files.iter().all(|f| f.size > 0 && f.sha256.len() == 64));
    }
    let root = tempfile::tempdir().unwrap();
    let out = engine(
        &[
            "models",
            "verify",
            "--models-dir",
            root.path().to_str().unwrap(),
        ],
        &[],
    );
    assert_eq!(out.status.code(), Some(1));
    let stderr = text(&out.stderr);
    assert!(!stderr.contains("models lock"), "{stderr}");
}

// ---- lock ---------------------------------------------------------------------------------

#[test]
fn lock_writes_the_hashes_of_what_is_on_disk_and_keeps_the_comments() {
    let root = tempfile::tempdir().unwrap();
    place(root.path(), &files());
    let manifest_dir = tempfile::tempdir().unwrap();
    let manifest = manifest_dir.path().join("manifest.toml");
    let body = format!("# kept\n{}", fixture_manifest(&files(), false));
    std::fs::write(&manifest, &body).unwrap();

    let out = engine(
        &[
            "models",
            "lock",
            "--set",
            "fixture",
            "--models-dir",
            root.path().to_str().unwrap(),
            "--manifest",
            manifest.to_str().unwrap(),
            "--write",
        ],
        &[],
    );
    assert_eq!(out.status.code(), Some(0), "{}", text(&out.stderr));
    let locked = std::fs::read_to_string(&manifest).unwrap();
    assert!(locked.starts_with("# kept\n"));
    let parsed = Manifest::parse(&locked).unwrap();
    assert!(parsed.set("fixture").unwrap().is_locked());
    assert_eq!(
        parsed.set("fixture").unwrap().files[0].sha256,
        sha(b"alpha")
    );
    provision::verify(root.path(), &parsed, "fixture").unwrap();
}

// ---- pull ---------------------------------------------------------------------------------

/// Serves `/acme/models/resolve/<revision>/<name>` from memory; counts the requests.
async fn serve_fixture(
    files: BTreeMap<&'static str, &'static [u8]>,
) -> (std::net::SocketAddr, Arc<std::sync::atomic::AtomicUsize>) {
    use axum::Router;
    use axum::extract::{Path as AxPath, State};
    use axum::http::StatusCode;
    use axum::routing::get;
    use std::sync::atomic::{AtomicUsize, Ordering};

    #[derive(Clone)]
    struct Shared(Arc<BTreeMap<&'static str, &'static [u8]>>, Arc<AtomicUsize>);
    async fn handler(
        State(s): State<Shared>,
        AxPath((rev, name)): AxPath<(String, String)>,
    ) -> Result<Vec<u8>, StatusCode> {
        s.1.fetch_add(1, Ordering::SeqCst);
        if rev != REVISION {
            return Err(StatusCode::NOT_FOUND);
        }
        s.0.get(name.as_str())
            .map(|b| b.to_vec())
            .ok_or(StatusCode::NOT_FOUND)
    }
    let hits = Arc::new(AtomicUsize::new(0));
    let app = Router::new()
        .route("/acme/models/resolve/{rev}/{*name}", get(handler))
        .with_state(Shared(Arc::new(files), Arc::clone(&hits)));
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    tokio::spawn(async move {
        let _ = axum::serve(listener, app).await;
    });
    (addr, hits)
}

async fn pull_cli(manifest: &Path, root: &Path, addr: std::net::SocketAddr) -> Output {
    let (manifest, root, endpoint) = (
        manifest.to_str().unwrap().to_owned(),
        root.to_str().unwrap().to_owned(),
        format!("http://{addr}"),
    );
    tokio::task::spawn_blocking(move || {
        engine(
            &[
                "models",
                "pull",
                "--set",
                "fixture",
                "--models-dir",
                &root,
                "--manifest",
                &manifest,
            ],
            &[("HF_ENDPOINT", &endpoint)],
        )
    })
    .await
    .unwrap()
}

#[tokio::test]
async fn pull_downloads_hashes_verifies_and_skips_what_is_already_there() {
    let (addr, hits) = serve_fixture(files()).await;
    let root = tempfile::tempdir().unwrap();
    let mdir = tempfile::tempdir().unwrap();
    let manifest = mdir.path().join("m.toml");
    std::fs::write(&manifest, fixture_manifest(&files(), true)).unwrap();

    let out = pull_cli(&manifest, root.path(), addr).await;
    assert_eq!(out.status.code(), Some(0), "{}", text(&out.stderr));
    assert!(
        text(&out.stdout).contains("downloaded 2"),
        "{}",
        text(&out.stdout)
    );
    assert!(text(&out.stdout).contains("CC-BY-4.0"));
    // The download says how far it is on stderr, ending at the whole set.
    assert!(
        text(&out.stderr).contains("downloading fixture: 100%"),
        "{}",
        text(&out.stderr)
    );
    let parsed = Manifest::parse(&std::fs::read_to_string(&manifest).unwrap()).unwrap();
    provision::verify(root.path(), &parsed, "fixture").unwrap();
    assert!(
        !root
            .path()
            .join("fixture")
            .join(REVISION)
            .join("a.bin.partial")
            .exists(),
        "no partial file is left behind"
    );

    let before = hits.load(std::sync::atomic::Ordering::SeqCst);
    let again = pull_cli(&manifest, root.path(), addr).await;
    assert!(text(&again.stdout).contains("downloaded 0, already present 2"));
    assert_eq!(
        hits.load(std::sync::atomic::Ordering::SeqCst),
        before,
        "no request"
    );
}

#[tokio::test]
async fn pull_creates_the_folders_of_a_file_in_a_subdirectory() {
    // A sentence-transformers set lists `1_Pooling/config.json`.
    let nested: BTreeMap<&'static str, &'static [u8]> = BTreeMap::from([
        ("a.bin", &b"alpha"[..]),
        ("1_Pooling/config.json", &b"{}"[..]),
    ]);
    let (addr, _) = serve_fixture(nested.clone()).await;
    let root = tempfile::tempdir().unwrap();
    let mdir = tempfile::tempdir().unwrap();
    let manifest = mdir.path().join("m.toml");
    std::fs::write(&manifest, fixture_manifest(&nested, true)).unwrap();

    let out = pull_cli(&manifest, root.path(), addr).await;
    assert_eq!(out.status.code(), Some(0), "{}", text(&out.stderr));
    let parsed = Manifest::parse(&std::fs::read_to_string(&manifest).unwrap()).unwrap();
    provision::verify(root.path(), &parsed, "fixture").unwrap();
}

#[tokio::test]
async fn pull_refuses_a_file_that_is_not_what_the_manifest_pins() {
    let mut served = files();
    served.insert("b.bin", b"tampered-on-the-server");
    let (addr, _) = serve_fixture(served).await;
    let root = tempfile::tempdir().unwrap();
    let mdir = tempfile::tempdir().unwrap();
    let manifest = mdir.path().join("m.toml");
    std::fs::write(&manifest, fixture_manifest(&files(), true)).unwrap();

    let out = pull_cli(&manifest, root.path(), addr).await;
    assert_eq!(out.status.code(), Some(1));
    let stderr = text(&out.stderr);
    assert!(
        stderr.contains("b.bin") && stderr.contains("manifest pins"),
        "{stderr}"
    );
    let dir = root.path().join("fixture").join(REVISION);
    assert!(dir.join("a.bin").is_file());
    assert!(!dir.join("b.bin").exists() && !dir.join("b.bin.partial").exists());
}

#[tokio::test]
async fn pull_of_an_unlocked_set_downloads_and_says_it_checked_nothing() {
    let (addr, _) = serve_fixture(files()).await;
    let root = tempfile::tempdir().unwrap();
    let mdir = tempfile::tempdir().unwrap();
    let manifest = mdir.path().join("m.toml");
    std::fs::write(&manifest, fixture_manifest(&files(), false)).unwrap();

    let out = pull_cli(&manifest, root.path(), addr).await;
    assert_eq!(out.status.code(), Some(0), "{}", text(&out.stderr));
    assert!(
        text(&out.stdout).contains("does not lock this set"),
        "{}",
        text(&out.stdout)
    );
}

#[tokio::test]
async fn a_server_error_is_a_failed_pull_not_an_empty_file() {
    let (addr, _) = serve_fixture(BTreeMap::new()).await;
    let root = tempfile::tempdir().unwrap();
    let mdir = tempfile::tempdir().unwrap();
    let manifest = mdir.path().join("m.toml");
    std::fs::write(&manifest, fixture_manifest(&files(), true)).unwrap();
    let out = pull_cli(&manifest, root.path(), addr).await;
    assert_eq!(out.status.code(), Some(1));
    assert!(text(&out.stderr).contains("404"), "{}", text(&out.stderr));
}

/// The engine image shipped without a CA store, and the pull said only "builder error": the
/// TLS verifier refuses to build with no roots, and reqwest's message hides that cause. An empty
/// `SSL_CERT_FILE` / `SSL_CERT_DIR` is that image (rustls-native-certs reads only those when set).
#[tokio::test]
async fn a_pull_without_a_ca_store_names_the_missing_certificates() {
    let (addr, hits) = serve_fixture(files()).await;
    let root = tempfile::tempdir().unwrap();
    let mdir = tempfile::tempdir().unwrap();
    let manifest = mdir.path().join("m.toml");
    std::fs::write(&manifest, fixture_manifest(&files(), true)).unwrap();
    let certs = tempfile::tempdir().unwrap();
    let bundle = certs.path().join("empty.pem");
    std::fs::write(&bundle, b"").unwrap();
    let (m, r, endpoint, file, dir) = (
        manifest.to_str().unwrap().to_owned(),
        root.path().to_str().unwrap().to_owned(),
        format!("http://{addr}"),
        bundle.to_str().unwrap().to_owned(),
        certs.path().to_str().unwrap().to_owned(),
    );
    let out = tokio::task::spawn_blocking(move || {
        engine(
            &[
                "models",
                "pull",
                "--set",
                "fixture",
                "--models-dir",
                &r,
                "--manifest",
                &m,
            ],
            &[
                ("HF_ENDPOINT", &endpoint),
                ("SSL_CERT_FILE", &file),
                ("SSL_CERT_DIR", &dir),
            ],
        )
    })
    .await
    .unwrap();
    assert_eq!(out.status.code(), Some(1), "{}", text(&out.stderr));
    let stderr = text(&out.stderr);
    assert!(
        stderr.contains("No CA certificates were loaded"),
        "the cause must reach the operator: {stderr}"
    );
    assert_eq!(hits.load(std::sync::atomic::Ordering::SeqCst), 0);
}

// ---- status -------------------------------------------------------------------------------

#[test]
fn status_exits_0_only_when_verified() {
    let root = tempfile::tempdir().unwrap();
    place(root.path(), &files());
    let mdir = tempfile::tempdir().unwrap();
    let manifest = mdir.path().join("m.toml");
    std::fs::write(&manifest, fixture_manifest(&files(), true)).unwrap();
    let args = |extra: &str| {
        engine(
            &[
                "models",
                extra,
                "--set",
                "fixture",
                "--models-dir",
                root.path().to_str().unwrap(),
                "--manifest",
                manifest.to_str().unwrap(),
            ],
            &[],
        )
    };
    let before = args("status");
    assert_eq!(before.status.code(), Some(1));
    assert_eq!(text(&before.stdout).trim(), "unverified");
    assert_eq!(args("verify").status.code(), Some(0));
    let after = args("status");
    assert_eq!(after.status.code(), Some(0));
    assert_eq!(text(&after.stdout).trim(), "verified");
}

#[test]
fn the_gender_set_is_the_revision_the_parity_sets_file_pins() {
    let parity: serde_json::Value = serde_json::from_str(include_str!(
        "../../../../docs/results/benchmark-corpus/model_parity_sets.json"
    ))
    .unwrap();
    let entry = parity["models"]
        .as_array()
        .and_then(|models| models.iter().find(|m| m["id"] == "gender"))
        .expect("the parity file lists the gender model");
    let gender = Manifest::embedded().unwrap().set("gender").unwrap().clone();
    assert_eq!(entry["repo"], gender.repository.as_str());
    assert_eq!(entry["revision"], gender.revision.as_str());
    assert_eq!(entry["licence"], gender.license.as_str());
    let files: Vec<&str> = gender.files.iter().map(|f| f.name.as_str()).collect();
    assert_eq!(
        files,
        [
            "model.safetensors",
            "config.json",
            "preprocessor_config.json"
        ]
    );
}

#[test]
fn models_tune_in_a_build_without_cuda_exits_4_with_the_typed_error() {
    let out = engine(&["models", "tune", "--set", "diar", "--dry-run"], &[]);
    assert_eq!(out.status.code(), Some(4), "{}", text(&out.stderr));
    assert!(text(&out.stderr).contains("not built for CUDA"));
}

#[test]
fn models_tune_refuses_a_set_that_is_not_diar() {
    let out = engine(&["models", "tune", "--set", "parakeet"], &[]);
    assert_eq!(out.status.code(), Some(2), "{}", text(&out.stderr));
}
