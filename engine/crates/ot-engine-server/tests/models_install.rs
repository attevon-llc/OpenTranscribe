//! A model set installed from the admin surface (`models::install::Installer`): the hashes the
//! manifest pins are enforced, a set whose licence has no acceptance is refused before anything is
//! fetched, a second install resumes from the files on disk, and a finished install leaves the
//! set verified. An optional set is removed only once the engine stops serving it, and only its own
//! files go. A local server stands in for the Hub; no GPU, no stack.

#![expect(
    clippy::unwrap_used,
    reason = "test helpers; a failed unwrap is a failed test"
)]

use std::collections::BTreeMap;
use std::path::Path;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};

use ot_engine_config::NativeWeights;
use ot_engine_server::models::acceptance::{self, AcceptedBy, Method, Record};
use ot_engine_server::models::install::{Activate, Failure, Installer, Kept, Phase, Refused};
use ot_engine_server::models::manifest::Manifest;
use ot_engine_server::models::provision::{MARKER, State};
use ot_engine_server::models::pull::PullOptions;
use sha2::{Digest, Sha256};
use tokio::sync::Notify;

const REVISION: &str = "0123456789abcdef0123456789abcdef01234567";
const A: &[u8] = b"alpha";
const B: &[u8] = b"bravo-bravo";
const LICENCE: &[u8] = b"The Example Model Licence, version 1\n";

fn sha(bytes: &[u8]) -> String {
    ot_engine_server::models::hex(&Sha256::digest(bytes))
}

fn file(set: &str, name: &str, body: &[u8]) -> String {
    format!(
        "[[sets.{set}.files]]\nname = \"{name}\"\nsize = {}\nsha256 = \"{}\"\n",
        body.len(),
        sha(body)
    )
}

/// `plain`: two ungated files, optional. `licensed`: a licence to accept, then one file. `base`:
/// one file a default install provisions.
fn manifest() -> Manifest {
    let text = format!(
        "schema = 1\n\
         [sets.base]\nrepository = \"acme/base\"\nrevision = \"{REVISION}\"\ndir = \"base\"\n\
         license = \"MIT\"\ngated = false\n{}\
         [sets.plain]\nrepository = \"acme/plain\"\nrevision = \"{REVISION}\"\ndir = \"plain\"\n\
         license = \"MIT\"\ngated = false\noptional = true\n{}{}\
         [sets.licensed]\nrepository = \"acme/licensed\"\nrevision = \"{REVISION}\"\n\
         dir = \"licensed\"\nlicense = \"LicenseRef-Example\"\ngated = false\n\
         [sets.licensed.acceptance]\nlicence_id = \"example-model-licence\"\nfile = \"LICENSE\"\n\
         url = \"https://example.com/licence\"\n{}{}",
        file("base", "a.bin", A),
        file("plain", "a.bin", A),
        file("plain", "b.bin", B),
        file("licensed", "LICENSE", LICENCE),
        file("licensed", "w.bin", A),
    );
    Manifest::parse(&text).unwrap()
}

/// The fake Hub: what it answers per file name, every name asked for, and an optional gate the
/// handler waits on before it answers.
#[derive(Clone)]
struct Hub {
    files: Arc<BTreeMap<String, Vec<u8>>>,
    asked: Arc<Mutex<Vec<String>>>,
    hits: Arc<AtomicUsize>,
    arrived: Arc<Notify>,
    gate: Option<Arc<Notify>>,
}

async fn serve(files: &[(&str, &[u8])], gate: Option<Arc<Notify>>) -> (String, Hub) {
    use axum::Router;
    use axum::extract::{Path as AxPath, State};
    use axum::http::StatusCode;
    use axum::routing::get;

    async fn handler(
        State(hub): State<Hub>,
        AxPath((_repo, _rev, name)): AxPath<(String, String, String)>,
    ) -> Result<Vec<u8>, StatusCode> {
        hub.hits.fetch_add(1, Ordering::SeqCst);
        hub.asked.lock().unwrap().push(name.clone());
        hub.arrived.notify_one();
        if let Some(gate) = &hub.gate {
            gate.notified().await;
        }
        hub.files.get(&name).cloned().ok_or(StatusCode::NOT_FOUND)
    }
    let hub = Hub {
        files: Arc::new(
            files
                .iter()
                .map(|(n, b)| ((*n).to_owned(), b.to_vec()))
                .collect(),
        ),
        asked: Arc::default(),
        hits: Arc::default(),
        arrived: Arc::default(),
        gate,
    };
    let app = Router::new()
        .route("/acme/{repo}/resolve/{rev}/{*name}", get(handler))
        .with_state(hub.clone());
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let endpoint = format!("http://{}", listener.local_addr().unwrap());
    tokio::spawn(async move {
        let _ = axum::serve(listener, app).await;
    });
    (endpoint, hub)
}

fn installer(root: &Path, endpoint: &str) -> Arc<Installer> {
    Arc::new(Installer::new(
        root.to_owned(),
        manifest(),
        PullOptions {
            endpoint: endpoint.to_owned(),
            token: None,
        },
        NativeWeights::F16,
    ))
}

/// Starts `set` and waits for its task to end.
async fn install(inst: &Arc<Installer>, set: &str) -> ot_engine_server::models::install::JobView {
    let (_, handle) = inst.start(set).unwrap();
    handle.await.unwrap();
    inst.job(set).unwrap()
}

#[tokio::test]
async fn an_install_pulls_verifies_and_marks_the_set_installed() {
    let (endpoint, _hub) = serve(&[("a.bin", A), ("b.bin", B)], None).await;
    let root = tempfile::tempdir().unwrap();
    let inst = installer(root.path(), &endpoint);
    assert_eq!(inst.state("plain").state, State::Unverified);

    let job = install(&inst, "plain").await;

    assert_eq!(job.phase, Phase::Installed, "{job:?}");
    assert_eq!(job.bytes_total, (A.len() + B.len()) as u64);
    assert_eq!(job.bytes_done, job.bytes_total);
    assert!(root.path().join(MARKER).is_file());
    assert_eq!(inst.state("plain").state, State::Verified);
}

#[tokio::test]
async fn a_file_that_is_not_its_pin_fails_the_install_and_is_not_moved_into_place() {
    let (endpoint, _hub) = serve(&[("a.bin", A), ("b.bin", b"tampered")], None).await;
    let root = tempfile::tempdir().unwrap();
    let inst = installer(root.path(), &endpoint);

    let job = install(&inst, "plain").await;

    assert_eq!(job.phase, Phase::Failed);
    let (kind, message) = job.failure.unwrap();
    assert_eq!(kind, Failure::Mismatch);
    assert!(
        message.contains("b.bin") && message.contains("the manifest pins"),
        "{message}"
    );
    let dir = root.path().join("plain").join(REVISION);
    assert!(!dir.join("b.bin").exists());
    assert!(!dir.join("b.bin.partial").exists());
    assert_ne!(inst.state("plain").state, State::Verified);
}

#[tokio::test]
async fn a_set_whose_licence_is_not_accepted_is_refused_before_anything_is_fetched() {
    let (endpoint, hub) = serve(&[("LICENSE", LICENCE), ("w.bin", A)], None).await;
    let root = tempfile::tempdir().unwrap();
    let inst = installer(root.path(), &endpoint);

    let refused = inst.start("licensed").unwrap_err();

    assert!(matches!(refused, Refused::Licence(_)), "{refused:?}");
    assert!(refused.to_string().contains("example-model-licence"));
    assert_eq!(hub.hits.load(Ordering::SeqCst), 0);
    assert!(inst.job("licensed").is_none());
}

#[tokio::test]
async fn the_acceptance_the_api_records_lets_the_licensed_set_install() {
    let (endpoint, _hub) = serve(&[("LICENSE", LICENCE), ("w.bin", A)], None).await;
    let root = tempfile::tempdir().unwrap();
    let inst = installer(root.path(), &endpoint);
    let set = inst.manifest().set("licensed").unwrap().clone();
    let by = AcceptedBy {
        kind: "app_user".into(),
        os_user: None,
        host: None,
        user_uuid: Some("00000000-0000-0000-0000-000000000001".into()),
    };
    let record = Record::now("licensed", &set, by, Method::AdminUi).unwrap();
    acceptance::append(root.path(), &record).unwrap();

    let job = install(&inst, "licensed").await;

    assert_eq!(job.phase, Phase::Installed, "{job:?}");
    assert_eq!(inst.state("licensed").state, State::Verified);
}

#[tokio::test]
async fn a_second_install_keeps_the_files_already_on_disk_with_their_pin() {
    let (endpoint, hub) = serve(&[("a.bin", A), ("b.bin", B)], None).await;
    let root = tempfile::tempdir().unwrap();
    let dir = root.path().join("plain").join(REVISION);
    std::fs::create_dir_all(&dir).unwrap();
    std::fs::write(dir.join("a.bin"), A).unwrap();
    let inst = installer(root.path(), &endpoint);

    let job = install(&inst, "plain").await;

    assert_eq!(job.phase, Phase::Installed, "{job:?}");
    assert_eq!(*hub.asked.lock().unwrap(), vec!["b.bin".to_owned()]);
    assert_eq!(job.bytes_done, job.bytes_total);
}

#[tokio::test]
async fn one_install_runs_at_a_time_and_a_cancel_stops_it_without_a_partial_file() {
    let gate = Arc::new(Notify::new());
    let (endpoint, hub) = serve(&[("a.bin", A), ("b.bin", B)], Some(Arc::clone(&gate))).await;
    let root = tempfile::tempdir().unwrap();
    let inst = installer(root.path(), &endpoint);
    let (started, handle) = inst.start("plain").unwrap();
    assert_eq!(started.phase, Phase::Pulling);
    // The first request is in the handler, held at the gate.
    tokio::time::timeout(std::time::Duration::from_secs(30), hub.arrived.notified())
        .await
        .unwrap();

    assert_eq!(
        inst.start("plain").unwrap_err(),
        Refused::Busy("plain".into())
    );
    assert!(
        matches!(inst.uninstall("licensed", &[]).await, Err(Kept::Busy(_))),
        "nothing is removed while an install runs"
    );
    assert!(inst.cancel("plain"));
    gate.notify_one();
    handle.await.unwrap();

    assert_eq!(inst.job("plain").unwrap().phase, Phase::Cancelled);
    assert!(
        !inst.cancel("plain"),
        "an ended install has nothing to stop"
    );
    let dir = root.path().join("plain").join(REVISION);
    assert!(!dir.join("a.bin").exists() && !dir.join("a.bin.partial").exists());
    assert_eq!(inst.state("plain").state, State::Unverified);
}

#[tokio::test]
async fn an_unknown_set_is_refused() {
    let root = tempfile::tempdir().unwrap();
    let inst = installer(root.path(), "http://127.0.0.1:9");
    assert_eq!(
        inst.start("nope").unwrap_err(),
        Refused::UnknownSet("nope".into())
    );
}

/// An activation hook that records the sets it was handed, serves `plain` and fails `licensed`;
/// it withdraws `plain` unless `busy`.
#[derive(Default)]
struct Recorder(Mutex<Vec<String>>, AtomicBool);

impl Activate for Recorder {
    fn activate(&self, set: &str) -> Result<Option<String>, String> {
        self.0.lock().unwrap().push(set.to_owned());
        match set {
            "plain" => Ok(Some("plain-model".to_owned())),
            _ => Err("the card refused it".to_owned()),
        }
    }

    fn deactivate(&self, set: &str) -> Result<Option<String>, String> {
        match set {
            "plain" if self.1.load(Ordering::Relaxed) => Err("plain-model has work".to_owned()),
            "plain" => Ok(Some("plain-model".to_owned())),
            _ => Ok(None),
        }
    }
}

fn activating(root: &Path, endpoint: &str, hook: &Arc<Recorder>) -> Arc<Installer> {
    let inst = Installer::new(
        root.to_owned(),
        manifest(),
        PullOptions {
            endpoint: endpoint.to_owned(),
            token: None,
        },
        NativeWeights::F16,
    )
    .with_activators(vec![Arc::clone(hook) as Arc<dyn Activate>]);
    Arc::new(inst)
}

#[tokio::test]
async fn a_verified_set_is_handed_to_the_hooks_and_served_without_a_restart() {
    let (endpoint, _hub) = serve(&[("a.bin", A), ("b.bin", B)], None).await;
    let root = tempfile::tempdir().unwrap();
    let hook = Arc::new(Recorder::default());
    let inst = activating(root.path(), &endpoint, &hook);
    assert!(inst.activated().is_empty());

    let job = install(&inst, "plain").await;

    assert_eq!(job.phase, Phase::Installed, "{job:?}");
    assert_eq!(*hook.0.lock().unwrap(), vec!["plain".to_owned()]);
    assert_eq!(inst.activated(), vec!["plain-model".to_owned()]);
}

#[tokio::test]
async fn a_hook_that_cannot_register_the_set_leaves_it_installed_for_the_next_start() {
    let (endpoint, _hub) = serve(&[("LICENSE", LICENCE), ("w.bin", A)], None).await;
    let root = tempfile::tempdir().unwrap();
    let hook = Arc::new(Recorder::default());
    let inst = activating(root.path(), &endpoint, &hook);
    let set = inst.manifest().set("licensed").unwrap().clone();
    let by = AcceptedBy {
        kind: "app_user".into(),
        os_user: None,
        host: None,
        user_uuid: Some("00000000-0000-0000-0000-000000000001".into()),
    };
    acceptance::append(
        root.path(),
        &Record::now("licensed", &set, by, Method::AdminUi).unwrap(),
    )
    .unwrap();

    let job = install(&inst, "licensed").await;

    assert_eq!(job.phase, Phase::Installed, "{job:?}");
    assert_eq!(*hook.0.lock().unwrap(), vec!["licensed".to_owned()]);
    assert!(inst.activated().is_empty());
    assert_eq!(inst.state("licensed").state, State::Verified);
}

#[tokio::test]
async fn a_set_that_does_not_verify_is_never_handed_to_the_hooks() {
    let (endpoint, _hub) = serve(&[("a.bin", A), ("b.bin", b"tampered")], None).await;
    let root = tempfile::tempdir().unwrap();
    let hook = Arc::new(Recorder::default());
    let inst = activating(root.path(), &endpoint, &hook);

    assert_eq!(install(&inst, "plain").await.phase, Phase::Failed);

    assert!(hook.0.lock().unwrap().is_empty());
    assert!(inst.activated().is_empty());
}

#[tokio::test]
async fn a_removed_set_is_withdrawn_first_then_its_files_and_marker_line_go() {
    let (endpoint, _hub) = serve(&[("a.bin", A), ("b.bin", B)], None).await;
    let root = tempfile::tempdir().unwrap();
    let hook = Arc::new(Recorder::default());
    let inst = activating(root.path(), &endpoint, &hook);
    assert_eq!(install(&inst, "plain").await.phase, Phase::Installed);
    let served = inst.activated();

    assert!(inst.uninstall("plain", &served).await.unwrap());

    assert!(inst.activated().is_empty());
    assert_eq!(inst.withdrawn(), vec!["plain-model".to_owned()]);
    assert_eq!(inst.state("plain").state, State::Unverified);
    assert!(!root.path().join("plain").exists());
    assert!(root.path().join(MARKER).is_file());
    assert!(
        inst.job("plain").is_none(),
        "the ended install is not shown for a removed set"
    );
    assert!(
        !inst.uninstall("plain", &[]).await.unwrap(),
        "nothing left to remove"
    );

    assert_eq!(install(&inst, "plain").await.phase, Phase::Installed);
    assert_eq!(inst.activated(), vec!["plain-model".to_owned()]);
    assert!(
        inst.withdrawn().is_empty(),
        "installed again, it is served again"
    );
}

#[tokio::test]
async fn a_model_the_engine_cannot_stop_serving_keeps_its_files() {
    let (endpoint, _hub) = serve(&[("a.bin", A), ("b.bin", B)], None).await;
    let root = tempfile::tempdir().unwrap();
    let hook = Arc::new(Recorder::default());
    let inst = activating(root.path(), &endpoint, &hook);
    assert_eq!(install(&inst, "plain").await.phase, Phase::Installed);
    hook.1.store(true, Ordering::Relaxed);

    let refused = inst.uninstall("plain", &inst.activated()).await;

    assert_eq!(refused, Err(Kept::InUse("plain-model has work".to_owned())));
    assert_eq!(inst.state("plain").state, State::Verified);
    assert_eq!(inst.activated(), vec!["plain-model".to_owned()]);

    // Served from the start with no hook to withdraw it (a live streaming model).
    let unhooked = installer(root.path(), &endpoint);
    assert!(matches!(
        unhooked.uninstall("plain", &["plain".to_owned()]).await,
        Err(Kept::InUse(_))
    ));
    assert_eq!(unhooked.state("plain").state, State::Verified);
}

#[tokio::test]
async fn a_default_or_unknown_set_is_never_removed() {
    let (endpoint, _hub) = serve(&[("a.bin", A)], None).await;
    let root = tempfile::tempdir().unwrap();
    let inst = installer(root.path(), &endpoint);
    assert_eq!(install(&inst, "base").await.phase, Phase::Installed);

    assert_eq!(
        inst.uninstall("base", &[]).await,
        Err(Kept::Required("base".to_owned()))
    );
    assert_eq!(
        inst.uninstall("nope", &[]).await,
        Err(Kept::UnknownSet("nope".to_owned()))
    );
    assert_eq!(inst.state("base").state, State::Verified);
}

#[cfg(unix)]
#[tokio::test]
async fn a_store_that_cannot_lose_the_files_is_found_before_the_model_stops_serving() {
    let (endpoint, _hub) = serve(&[("a.bin", A), ("b.bin", B)], None).await;
    let root = tempfile::tempdir().unwrap();
    let hook = Arc::new(Recorder::default());
    let inst = activating(root.path(), &endpoint, &hook);
    assert_eq!(install(&inst, "plain").await.phase, Phase::Installed);
    // The `--fresh` stack: the set's directory is a link to a shared cache outside the root.
    let cache = tempfile::tempdir().unwrap();
    std::fs::rename(root.path().join("plain"), cache.path().join("plain")).unwrap();
    std::os::unix::fs::symlink(cache.path().join("plain"), root.path().join("plain")).unwrap();

    let refused = inst.uninstall("plain", &inst.activated()).await;

    assert!(
        matches!(refused, Err(Kept::NotWritable { .. })),
        "{refused:?}"
    );
    assert_eq!(
        inst.activated(),
        vec!["plain-model".to_owned()],
        "the model never stopped serving"
    );
    assert!(inst.withdrawn().is_empty());
    assert!(cache.path().join("plain").exists());
}

#[tokio::test]
async fn a_removal_that_fails_after_the_model_stopped_serving_serves_it_again() {
    let (endpoint, _hub) = serve(&[("a.bin", A), ("b.bin", B)], None).await;
    let root = tempfile::tempdir().unwrap();
    let hook = Arc::new(Recorder::default());
    let inst = activating(root.path(), &endpoint, &hook);
    assert_eq!(install(&inst, "plain").await.phase, Phase::Installed);
    let activations = hook.0.lock().unwrap().len();
    // The provisioning record cannot be rewritten, so the removal fails after the files went.
    std::fs::create_dir(root.path().join(format!("{MARKER}.tmp"))).unwrap();

    let failed = inst.uninstall("plain", &inst.activated()).await;

    assert!(matches!(failed, Err(Kept::Io { .. })), "{failed:?}");
    assert_eq!(
        inst.activated(),
        vec!["plain-model".to_owned()],
        "the model is served again, not left registered off"
    );
    assert!(inst.withdrawn().is_empty());
    assert_eq!(hook.0.lock().unwrap().len(), activations + 1);
}
