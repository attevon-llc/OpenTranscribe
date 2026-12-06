//! The playback cache: start-up wipe, atomic writes, LRU under the cap, idle TTL, pins, purge.

#![expect(
    clippy::unwrap_used,
    reason = "test helpers outside #[test] fns: any failure must fail the test"
)]

use std::time::Duration;

use ot_engine_playback::cache::{Cache, FileKey};

const A: &str = "0b9e9c1c-6f3e-4c43-9a43-5b1f8d1d0a01";
const B: &str = "0b9e9c1c-6f3e-4c43-9a43-5b1f8d1d0a02";
const C: &str = "0b9e9c1c-6f3e-4c43-9a43-5b1f8d1d0a03";

fn key(s: &str) -> FileKey {
    FileKey::parse(s).unwrap()
}

async fn put(cache: &Cache, file: &FileKey, bytes: usize) {
    let path = cache.rendition_dir(file, "r").join("seg-0.m4s");
    assert!(
        cache
            .write_atomic(file, &path, &vec![0; bytes])
            .await
            .unwrap()
    );
}

#[test]
fn only_uuid_characters_make_a_file_key() {
    assert!(FileKey::parse(A).is_some());
    assert!(FileKey::parse("0b9e9c1c6f3e4c439a435b1f8d1d0a01").is_some());
    for bad in [
        "../../etc/passwd",
        "",
        "a",
        "0b9e9c1c-6f3e-4c43-9a43-5b1f8d1d0a0/",
        &"a".repeat(37),
    ] {
        assert!(FileKey::parse(bad).is_none(), "{bad}");
    }
}

#[tokio::test]
async fn opening_the_cache_wipes_what_a_previous_process_left() {
    let dir = tempfile::tempdir().unwrap();
    std::fs::create_dir_all(dir.path().join(A).join("r")).unwrap();
    std::fs::write(dir.path().join(A).join("source"), b"old").unwrap();
    std::fs::write(dir.path().join("stray"), b"x").unwrap();
    let cache = Cache::open(dir.path().to_owned(), 1 << 20, Duration::from_secs(60))
        .await
        .unwrap();
    assert_eq!(std::fs::read_dir(dir.path()).unwrap().count(), 0);
    assert_eq!(cache.bytes(), 0);
}

#[tokio::test]
async fn a_segment_is_written_once_and_never_seen_half_written() {
    let dir = tempfile::tempdir().unwrap();
    let cache = Cache::open(dir.path().to_owned(), 1 << 20, Duration::from_secs(60))
        .await
        .unwrap();
    let file = key(A);
    let path = cache.rendition_dir(&file, "r").join("seg-0.m4s");
    assert!(cache.write_atomic(&file, &path, b"first").await.unwrap());
    assert!(!cache.write_atomic(&file, &path, b"second").await.unwrap());
    assert_eq!(std::fs::read(&path).unwrap(), b"first");
    assert!(!path.with_extension("m4s.tmp").exists());
    assert_eq!(cache.bytes(), 5);
}

#[tokio::test(start_paused = true)]
async fn the_least_recently_used_file_goes_first_when_over_the_cap() {
    let dir = tempfile::tempdir().unwrap();
    let cache = Cache::open(dir.path().to_owned(), 1000, Duration::from_secs(3600))
        .await
        .unwrap();
    let (a, b, c) = (key(A), key(B), key(C));
    put(&cache, &a, 400).await;
    tokio::time::advance(Duration::from_secs(1)).await;
    put(&cache, &b, 400).await;
    tokio::time::advance(Duration::from_secs(1)).await;
    put(&cache, &c, 400).await;
    tokio::time::advance(Duration::from_secs(1)).await;
    cache.touch(&a); // a is now the most recent
    let evicted = cache.sweep().await.unwrap();
    assert_eq!(
        evicted,
        std::slice::from_ref(&b),
        "down to at most 90 % of 1000, oldest first"
    );
    assert!(cache.file_dir(&a).exists());
    assert!(cache.file_dir(&c).exists());
    assert!(!cache.file_dir(&b).exists());
    assert_eq!(cache.bytes(), 800);
}

#[tokio::test(start_paused = true)]
async fn an_idle_file_expires_and_a_pinned_one_never_does() {
    let dir = tempfile::tempdir().unwrap();
    let cache = Cache::open(dir.path().to_owned(), 1 << 30, Duration::from_secs(60))
        .await
        .unwrap();
    let (a, b) = (key(A), key(B));
    put(&cache, &a, 10).await;
    put(&cache, &b, 10).await;
    cache.pin(&b);
    tokio::time::advance(Duration::from_secs(59)).await;
    assert!(cache.sweep().await.unwrap().is_empty());
    tokio::time::advance(Duration::from_secs(2)).await;
    assert_eq!(cache.sweep().await.unwrap(), [a]);
    assert!(cache.file_dir(&b).exists(), "pinned by a session");
    cache.unpin(&b);
    assert_eq!(cache.sweep().await.unwrap(), [b]);
}

#[tokio::test]
async fn a_purge_removes_the_file_and_tolerates_an_absent_one() {
    let dir = tempfile::tempdir().unwrap();
    let cache = Cache::open(dir.path().to_owned(), 1 << 20, Duration::from_secs(60))
        .await
        .unwrap();
    let a = key(A);
    put(&cache, &a, 10).await;
    cache.purge(&a).await.unwrap();
    assert!(!cache.file_dir(&a).exists());
    assert_eq!(cache.bytes(), 0);
    cache.purge(&a).await.unwrap();
}
