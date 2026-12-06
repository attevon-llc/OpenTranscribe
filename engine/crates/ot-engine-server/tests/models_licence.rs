//! `ot-engine models` and a set with a licence to accept (plan D15): nothing past the licence file
//! is downloaded, verified or served until the acceptance is on record, and only the exact
//! `--accept-licence` token counts. No GPU, no stack, a local server instead of the Hub.

#![expect(
    clippy::unwrap_used,
    reason = "test helpers; a failed unwrap is a failed test"
)]

use std::path::Path;
use std::process::{Command, Output, Stdio};
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};

use ot_engine_server::models::acceptance;
use ot_engine_server::models::manifest::Manifest;
use ot_engine_server::models::provision::{self, State};
use sha2::{Digest, Sha256};

const REVISION: &str = "0123456789abcdef0123456789abcdef01234567";
const LICENCE: &[u8] = b"The Example Model Licence, version 1\n";
const WEIGHTS: &[u8] = b"weights";

fn sha(bytes: &[u8]) -> String {
    ot_engine_server::models::hex(&Sha256::digest(bytes))
}

fn manifest_text() -> String {
    format!(
        "schema = 1\n[sets.fixture]\nrepository = \"acme/models\"\nrevision = \"{REVISION}\"\n\
         dir = \"fixture\"\nlicense = \"LicenseRef-Example\"\ngated = false\n\
         [sets.fixture.acceptance]\nlicence_id = \"example-model-licence\"\nfile = \"LICENSE\"\n\
         url = \"https://example.com/licence\"\n\
         [[sets.fixture.files]]\nname = \"LICENSE\"\nsize = {}\nsha256 = \"{}\"\n\
         [[sets.fixture.files]]\nname = \"w.bin\"\nsize = {}\nsha256 = \"{}\"\n\
         [sets.plain]\nrepository = \"acme/plain\"\nrevision = \"{REVISION}\"\ndir = \"plain\"\n\
         license = \"MIT\"\ngated = false\n\
         [[sets.plain.files]]\nname = \"p.bin\"\nsize = 0\nsha256 = \"\"\n",
        LICENCE.len(),
        sha(LICENCE),
        WEIGHTS.len(),
        sha(WEIGHTS)
    )
}

fn token() -> String {
    format!("example-model-licence@{}", &sha(LICENCE)[..12])
}

fn engine(args: &[&str], endpoint: &str) -> Output {
    Command::new(env!("CARGO_BIN_EXE_ot-engine"))
        .args(args)
        .env_clear()
        .env("HF_ENDPOINT", endpoint)
        .env("OT_OPERATOR", "ops")
        .env("OT_OPERATOR_HOST", "box")
        .stdin(Stdio::null())
        .output()
        .unwrap()
}

/// Serves the fixture repository; `licence` is what it answers for `LICENSE`.
async fn serve(licence: &'static [u8]) -> (String, Arc<AtomicUsize>) {
    use axum::Router;
    use axum::extract::{Path as AxPath, State};
    use axum::http::StatusCode;
    use axum::routing::get;

    #[derive(Clone)]
    struct Shared(&'static [u8], Arc<AtomicUsize>);
    async fn handler(
        State(s): State<Shared>,
        AxPath((_rev, name)): AxPath<(String, String)>,
    ) -> Result<Vec<u8>, StatusCode> {
        s.1.fetch_add(1, Ordering::SeqCst);
        match name.as_str() {
            "LICENSE" => Ok(s.0.to_vec()),
            "w.bin" => Ok(WEIGHTS.to_vec()),
            _ => Err(StatusCode::NOT_FOUND),
        }
    }
    let hits = Arc::new(AtomicUsize::new(0));
    let app = Router::new()
        .route("/acme/models/resolve/{rev}/{*name}", get(handler))
        .with_state(Shared(licence, Arc::clone(&hits)));
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let endpoint = format!("http://{}", listener.local_addr().unwrap());
    tokio::spawn(async move {
        let _ = axum::serve(listener, app).await;
    });
    (endpoint, hits)
}

struct Fixture {
    root: tempfile::TempDir,
    manifest: std::path::PathBuf,
    _dir: tempfile::TempDir,
}

fn fixture() -> Fixture {
    let dir = tempfile::tempdir().unwrap();
    let manifest = dir.path().join("m.toml");
    std::fs::write(&manifest, manifest_text()).unwrap();
    Fixture {
        root: tempfile::tempdir().unwrap(),
        manifest,
        _dir: dir,
    }
}

async fn cli(f: &Fixture, endpoint: &str, args: &[&str]) -> Output {
    let (root, manifest, endpoint) = (
        f.root.path().to_str().unwrap().to_owned(),
        f.manifest.to_str().unwrap().to_owned(),
        endpoint.to_owned(),
    );
    let args: Vec<String> = args.iter().map(|a| (*a).to_owned()).collect();
    tokio::task::spawn_blocking(move || {
        let mut all: Vec<&str> = args.iter().map(String::as_str).collect();
        all.extend(["--models-dir", &root, "--manifest", &manifest]);
        engine(&all, &endpoint)
    })
    .await
    .unwrap()
}

fn log_lines(root: &Path) -> Vec<String> {
    std::fs::read_to_string(acceptance::log_path(root))
        .unwrap_or_default()
        .lines()
        .map(str::to_owned)
        .collect()
}

#[tokio::test]
async fn pull_without_the_flag_stops_after_the_licence_file_and_records_nothing() {
    let (endpoint, hits) = serve(LICENCE).await;
    let f = fixture();
    let out = cli(&f, &endpoint, &["models", "pull", "--set", "fixture"]).await;
    assert_eq!(
        out.status.code(),
        Some(3),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    let stderr = String::from_utf8_lossy(&out.stderr);
    assert!(
        stderr.contains(&format!("--accept-licence {}", token())),
        "{stderr}"
    );
    assert_eq!(
        hits.load(Ordering::SeqCst),
        1,
        "only the licence file is fetched"
    );
    let dir = f.root.path().join("fixture").join(REVISION);
    assert!(dir.join("LICENSE").is_file() && !dir.join("w.bin").exists());
    assert!(log_lines(f.root.path()).is_empty());
}

#[tokio::test]
async fn a_flag_for_another_licence_version_is_refused() {
    let (endpoint, _) = serve(LICENCE).await;
    let f = fixture();
    for wrong in [
        "example-model-licence@000000000000",
        "other@aaaaaaaaaaaa",
        "example-model-licence",
    ] {
        let out = cli(
            &f,
            &endpoint,
            &[
                "models",
                "pull",
                "--set",
                "fixture",
                "--accept-licence",
                wrong,
            ],
        )
        .await;
        assert_eq!(out.status.code(), Some(3), "{wrong}");
    }
    assert!(log_lines(f.root.path()).is_empty());
    assert!(
        !f.root
            .path()
            .join("fixture")
            .join(REVISION)
            .join("w.bin")
            .exists()
    );
}

#[tokio::test]
async fn the_exact_token_records_one_line_and_pulls_the_set_and_is_not_asked_twice() {
    let (endpoint, _) = serve(LICENCE).await;
    let f = fixture();
    let accept = token();
    let args = [
        "models",
        "pull",
        "--set",
        "fixture",
        "--accept-licence",
        &accept,
    ];
    let out = cli(&f, &endpoint, &args).await;
    assert_eq!(
        out.status.code(),
        Some(0),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    let lines = log_lines(f.root.path());
    assert_eq!(lines.len(), 1);
    let record: serde_json::Value = serde_json::from_str(&lines[0]).unwrap();
    assert_eq!(record["model_id"], "fixture");
    assert_eq!(record["licence_sha256"], sha(LICENCE));
    assert_eq!(record["method"], "flag");
    assert_eq!(record["accepted_by"]["os_user"], "ops");
    assert!(
        f.root
            .path()
            .join("fixture")
            .join(REVISION)
            .join("w.bin")
            .is_file()
    );
    // Accepted already: a plain pull needs no flag and writes no second line.
    let again = cli(&f, &endpoint, &["models", "pull", "--set", "fixture"]).await;
    assert_eq!(again.status.code(), Some(0));
    assert_eq!(log_lines(f.root.path()).len(), 1);
}

#[tokio::test]
async fn a_licence_file_that_is_not_the_pinned_one_is_refused_before_anything_is_shown() {
    let (endpoint, _) = serve(b"A different licence, swapped upstream\n").await;
    let f = fixture();
    let accept = token();
    let out = cli(
        &f,
        &endpoint,
        &[
            "models",
            "pull",
            "--set",
            "fixture",
            "--accept-licence",
            &accept,
        ],
    )
    .await;
    assert_eq!(out.status.code(), Some(1));
    assert!(log_lines(f.root.path()).is_empty());
}

#[tokio::test]
async fn verify_and_the_serve_time_read_refuse_a_set_without_a_current_acceptance() {
    let (endpoint, _) = serve(LICENCE).await;
    let f = fixture();
    let accept = token();
    let pulled = cli(
        &f,
        &endpoint,
        &[
            "models",
            "pull",
            "--set",
            "fixture",
            "--accept-licence",
            &accept,
        ],
    )
    .await;
    assert_eq!(pulled.status.code(), Some(0));
    let manifest = Manifest::parse(&manifest_text()).unwrap();
    // Accepted: verify passes and the engine reads the set as verified.
    let ok = cli(&f, &endpoint, &["models", "verify", "--set", "fixture"]).await;
    assert_eq!(
        ok.status.code(),
        Some(0),
        "{}",
        String::from_utf8_lossy(&ok.stderr)
    );
    assert_eq!(
        provision::evaluate(f.root.path(), &manifest, "fixture").state,
        State::Verified
    );
    // The acceptance is withdrawn (the file removed): the files are all there, the set is not
    // loadable, and `verify` will not write a marker again.
    std::fs::remove_file(acceptance::log_path(f.root.path())).unwrap();
    let status = provision::evaluate(f.root.path(), &manifest, "fixture");
    assert_eq!(status.state, State::Failed);
    assert!(
        status.reason.contains("--accept-licence"),
        "{}",
        status.reason
    );
    let verify = cli(&f, &endpoint, &["models", "verify", "--set", "fixture"]).await;
    assert_eq!(verify.status.code(), Some(3));
}

#[tokio::test]
async fn list_leaves_a_licensed_set_out_and_gated_lists_it_with_its_token_and_state() {
    let (endpoint, _) = serve(LICENCE).await;
    let f = fixture();
    let plain = cli(&f, &endpoint, &["models", "list"]).await;
    assert_eq!(String::from_utf8_lossy(&plain.stdout), "plain\n");
    let gated = cli(&f, &endpoint, &["models", "list", "--gated"]).await;
    assert_eq!(
        String::from_utf8_lossy(&gated.stdout),
        format!("fixture\t{}\tpending\tabsent\n", token())
    );
    let accept = token();
    cli(
        &f,
        &endpoint,
        &[
            "models",
            "pull",
            "--set",
            "fixture",
            "--accept-licence",
            &accept,
        ],
    )
    .await;
    let gated = cli(&f, &endpoint, &["models", "list", "--gated"]).await;
    assert_eq!(
        String::from_utf8_lossy(&gated.stdout),
        format!("fixture\t{}\taccepted\tpresent\n", token())
    );
}
