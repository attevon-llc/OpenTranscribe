//! The model and kernel-cache mirror over an in-memory store (`object_store::memory::InMemory`),
//! so the sync runs for real against the store API with no network.

#![expect(
    clippy::unwrap_used,
    reason = "test setup; a failure there is a failed test"
)]

use std::path::Path;

use object_store::memory::InMemory;
use object_store::path::Path as ObjectPath;
use object_store::{ObjectStoreExt as _, PutPayload};
use ot_engine_server::mirror::kernel_cache::{self, Restored};
use ot_engine_server::mirror::{MirrorError, models};
use ot_engine_server::models::manifest::Manifest;
use ot_engine_server::models::provision::{self, State};
use sha2::{Digest, Sha256};

const REVISION: &str = "0123456789abcdef0123456789abcdef01234567";
const WEIGHTS: &[u8] = b"weights of the fixture model";
const CONFIG: &[u8] = b"{\"hidden\": 8}";

fn sha(bytes: &[u8]) -> String {
    ot_engine_server::models::hex(&Sha256::digest(bytes))
}

/// A locked two-file set `fixture`, and a locked set `other` the mirror never holds.
fn manifest() -> Manifest {
    Manifest::parse(&format!(
        "schema = 1\n\
         [sets.fixture]\nrepository = \"acme/models\"\nrevision = \"{REVISION}\"\n\
         dir = \"fixture\"\nlicense = \"Apache-2.0\"\ngated = false\n\
         [[sets.fixture.files]]\nname = \"model.bin\"\nsize = {}\nsha256 = \"{}\"\n\
         [[sets.fixture.files]]\nname = \"config.json\"\nsize = {}\nsha256 = \"{}\"\n\
         [sets.other]\nrepository = \"acme/other\"\nrevision = \"{REVISION}\"\n\
         dir = \"other\"\nlicense = \"Apache-2.0\"\ngated = false\n\
         [[sets.other.files]]\nname = \"model.bin\"\nsize = {}\nsha256 = \"{}\"\n",
        WEIGHTS.len(),
        sha(WEIGHTS),
        CONFIG.len(),
        sha(CONFIG),
        WEIGHTS.len(),
        sha(WEIGHTS),
    ))
    .unwrap()
}

async fn put(store: &InMemory, key: &str, bytes: &[u8]) {
    store
        .put(&ObjectPath::from(key), PutPayload::from(bytes.to_vec()))
        .await
        .unwrap();
}

async fn mirrored_fixture(weights: &[u8]) -> InMemory {
    let store = InMemory::new();
    put(
        &store,
        &format!("models/fixture/{REVISION}/model.bin"),
        weights,
    )
    .await;
    put(
        &store,
        &format!("models/fixture/{REVISION}/config.json"),
        CONFIG,
    )
    .await;
    store
}

#[tokio::test]
async fn a_mirrored_set_is_copied_verified_and_then_not_read_again() {
    let root = tempfile::tempdir().unwrap();
    let store = mirrored_fixture(WEIGHTS).await;
    let m = manifest();

    let first = models::sync(&store, "models", root.path(), &m)
        .await
        .unwrap();
    assert_eq!(first.copied, ["fixture"]);
    assert_eq!(first.absent, ["other"]);
    let dir = root.path().join("fixture").join(REVISION);
    assert_eq!(std::fs::read(dir.join("model.bin")).unwrap(), WEIGHTS);
    // `verify` wrote the marker the serving process reads.
    assert_eq!(
        provision::evaluate(root.path(), &m, "fixture").state,
        State::Verified
    );

    // A verified set is not fetched again: an emptied store changes nothing.
    let empty = InMemory::new();
    let again = models::sync(&empty, "models", root.path(), &m)
        .await
        .unwrap();
    assert_eq!(again.present, ["fixture"]);
    assert!(again.copied.is_empty());
}

#[tokio::test]
async fn a_mirrored_file_that_is_not_the_pinned_bytes_refuses_the_start() {
    let root = tempfile::tempdir().unwrap();
    let store = mirrored_fixture(b"weights someone swapped").await;

    let err = models::sync(&store, "models", root.path(), &manifest())
        .await
        .unwrap_err();
    let wanted = format!("models/fixture/{REVISION}/model.bin");
    assert!(
        matches!(&err, MirrorError::Mismatch { key, .. } if *key == wanted),
        "{err}"
    );
    // Nothing that failed the check is left where the engine would load it.
    let dir = root.path().join("fixture").join(REVISION);
    assert!(!dir.join("model.bin").exists());
    let leftovers: Vec<_> = std::fs::read_dir(&dir).unwrap().collect();
    assert!(leftovers.is_empty(), "{leftovers:?}");
}

#[tokio::test]
async fn a_set_the_mirror_holds_only_part_of_is_left_absent() {
    let root = tempfile::tempdir().unwrap();
    let store = InMemory::new();
    put(
        &store,
        &format!("models/fixture/{REVISION}/model.bin"),
        WEIGHTS,
    )
    .await;

    let out = models::sync(&store, "models", root.path(), &manifest())
        .await
        .unwrap();
    assert_eq!(out.absent, ["fixture", "other"]);
    assert_eq!(
        provision::evaluate(root.path(), &manifest(), "fixture").state,
        State::Unverified
    );
}

#[test]
fn the_kernel_cache_key_names_the_driver_and_the_family() {
    let a = kernel_cache::cache_key("kernel-cache", "580.95.05", "cuda-rtx30");
    assert_eq!(a, "kernel-cache/580.95.05/cuda-rtx30");
    assert_ne!(
        a,
        kernel_cache::cache_key("kernel-cache", "575.64", "cuda-rtx30")
    );
    assert_ne!(
        a,
        kernel_cache::cache_key("kernel-cache", "580.95.05", "cuda")
    );
}

fn write(dir: &Path, rel: &str, bytes: &[u8]) {
    let path = dir.join(rel);
    std::fs::create_dir_all(path.parent().unwrap()).unwrap();
    std::fs::write(path, bytes).unwrap();
}

#[tokio::test]
async fn a_published_cache_restores_on_the_next_engine_and_none_is_absent() {
    let store = InMemory::new();
    let key = kernel_cache::cache_key("kernel-cache", "580.95.05", "cuda-rtx30");
    let fresh = tempfile::tempdir().unwrap();
    assert_eq!(
        kernel_cache::restore(&store, &key, fresh.path())
            .await
            .unwrap(),
        Restored::Absent
    );

    let warm = tempfile::tempdir().unwrap();
    write(warm.path(), "ComputeCache/index", b"idx");
    write(warm.path(), "ComputeCache/0/1/abc", b"sass");
    write(
        warm.path(),
        "ComputeCache/0/1/abc.mirror-7.partial",
        b"half",
    );
    assert_eq!(
        kernel_cache::publish(&store, &key, warm.path())
            .await
            .unwrap(),
        2
    );

    assert_eq!(
        kernel_cache::restore(&store, &key, fresh.path())
            .await
            .unwrap(),
        Restored::Fetched(2)
    );
    assert_eq!(
        std::fs::read(fresh.path().join("ComputeCache/0/1/abc")).unwrap(),
        b"sass"
    );
    // Another driver's cache is a different key: nothing to restore.
    let other = kernel_cache::cache_key("kernel-cache", "590.10", "cuda-rtx30");
    assert_eq!(
        kernel_cache::restore(&store, &other, tempfile::tempdir().unwrap().path())
            .await
            .unwrap(),
        Restored::Absent
    );
}

#[tokio::test]
async fn an_index_naming_a_path_outside_the_cache_is_refused() {
    let store = InMemory::new();
    let index = format!(
        "{{\"schema\":1,\"files\":[{{\"path\":\"../escape\",\"size\":1,\"sha256\":\"{}\"}}]}}",
        sha(b"x")
    );
    put(&store, "k/index.json", index.as_bytes()).await;
    let dir = tempfile::tempdir().unwrap();
    let err = kernel_cache::restore(&store, "k", dir.path())
        .await
        .unwrap_err();
    assert!(matches!(err, MirrorError::Index { .. }), "{err}");
}

#[tokio::test]
async fn a_cache_file_that_differs_from_its_index_is_refused() {
    let store = InMemory::new();
    let index = format!(
        "{{\"schema\":1,\"files\":[{{\"path\":\"ComputeCache/a\",\"size\":4,\"sha256\":\"{}\"}}]}}",
        sha(b"good")
    );
    put(&store, "k/index.json", index.as_bytes()).await;
    put(&store, "k/files/ComputeCache/a", b"evil").await;
    let dir = tempfile::tempdir().unwrap();
    let err = kernel_cache::restore(&store, "k", dir.path())
        .await
        .unwrap_err();
    assert!(matches!(err, MirrorError::Mismatch { .. }), "{err}");
    assert!(!dir.path().join("ComputeCache/a").exists());
}
