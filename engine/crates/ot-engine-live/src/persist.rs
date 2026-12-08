//! The session archive: every sample the socket delivered, as one WAV object (plan W4 §13.3).
//!
//! `live/<file_uuid>/audio.wav` is written by multipart upload while the session runs, so a
//! session of any length needs no more than two parts in memory. [`object_store::WriteMultipart`]
//! is the part buffer: it never uploads a part below the chunk size (5 MiB on S3) except the
//! last, and keeps uploads in flight concurrently. This file adds what it does not know: the WAV
//! header, the SHA-256 of what was written, and the rule that the socket reader is never held up.
//!
//! A revoked session's upload is aborted, never completed ([`ArchiveSession::abort`]): nothing of
//! it is kept, and an erased file's archive cannot reappear after the API removed it.
//!
//! The header carries a placeholder data length of `0xFFFFFFFF` (the plan's named fallback; the
//! engine's decoder reads to the end of file). Re-uploading part 1 with the true length is L4-E2's,
//! after the wave's MinIO test proves part overwrite.
//!
//! An unfinished upload does not live forever: the bundled MinIO removes it once it is older than
//! `api stale_uploads_expiry` (24 h, pinned in compose; lifecycle rules do not act on multipart
//! uploads), and AWS S3 keeps it, billed, until a bucket `AbortIncompleteMultipartUpload` rule
//! ends it. A crashed session's audio is therefore recoverable only until that deadline.
//!
//! Docs: <https://docs.rs/object_store/0.14.2/object_store/struct.WriteMultipart.html> (`abort`),
//! <https://docs.rs/object_store/0.14.2/object_store/trait.MultipartUpload.html#tymethod.abort>,
//! S3 multipart limits <https://docs.aws.amazon.com/AmazonS3/latest/userguide/qfacts.html>.

use std::future::Future;
use std::pin::Pin;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};

use bytes::Bytes;
use object_store::path::Path as ObjectPath;
use object_store::{MultipartUpload, ObjectStore, ObjectStoreExt as _, WriteMultipart};
use sha2::{Digest, Sha256};
use tokio::sync::mpsc;
use tokio::task::JoinHandle;
use tokio_util::sync::CancellationToken;

use crate::error::LiveError;
use crate::parts::{Archive, ArchiveCfg, ArchiveOutcome, ArchiveSession};
use crate::protocol::SAMPLE_RATE;

/// The root the engine writes segments under (the API assembles `live/<file_uuid>/audio.wav`).
/// The key layout is a contract with `backend/app/services/live/archive_keys.py`: both sides are
/// tested against `tests/fixtures/archive_keys_golden.json`.
pub const PARTS_ROOT: &str = "live-parts";
/// Extension of a segment object: raw s16le, mono, 16 kHz, no header.
pub const SEGMENT_EXTENSION: &str = ".s16le";
/// Zero-padded decimal digits of the first-sample index in a segment key.
pub const SEGMENT_DIGITS: usize = 12;

/// The prefix of every segment of one file.
#[must_use]
pub fn parts_prefix(file_uuid: &str) -> String {
    format!("{PARTS_ROOT}/{file_uuid}/")
}

/// The key of the segment whose first sample is `first_sample` (16 kHz session time); `None`
/// when the index does not fit [`SEGMENT_DIGITS`] digits.
#[must_use]
pub fn segment_key(file_uuid: &str, first_sample: u64) -> Option<String> {
    (first_sample < 10_u64.pow(SEGMENT_DIGITS as u32)).then(|| {
        format!(
            "{}{first_sample:0width$}{SEGMENT_EXTENSION}",
            parts_prefix(file_uuid),
            width = SEGMENT_DIGITS
        )
    })
}

/// `(file_uuid, first_sample)` of a segment key; `None` for any other key.
#[must_use]
pub fn parse_segment_key(key: &str) -> Option<(&str, u64)> {
    let rest = key.strip_prefix(PARTS_ROOT)?.strip_prefix('/')?;
    let (file_uuid, name) = rest.split_once('/')?;
    let digits = name.strip_suffix(SEGMENT_EXTENSION)?;
    let uuid_ok = file_uuid.len() == 36
        && file_uuid.bytes().enumerate().all(|(i, b)| match i {
            8 | 13 | 18 | 23 => b == b'-',
            _ => b.is_ascii_digit() || (b'a'..=b'f').contains(&b),
        });
    (uuid_ok && digits.len() == SEGMENT_DIGITS && digits.bytes().all(|b| b.is_ascii_digit()))
        .then(|| digits.parse().ok().map(|n| (file_uuid, n)))?
}

/// S3's minimum size of every part but the last.
pub const PART_SIZE: usize = 5 * 1024 * 1024;
/// Frames queued between the socket reader and the uploader; a full queue loses audio, never time.
const QUEUE_FRAMES: usize = 256;
/// Parts uploading at once; with the part being filled, about two parts of audio are in memory.
const PARTS_IN_FLIGHT: usize = 2;
/// Bytes of the WAV header.
const HEADER_LEN: usize = 44;

/// Writes sessions' audio to an object store.
#[derive(Debug, Clone)]
pub struct LiveArchive {
    store: Arc<dyn ObjectStore>,
    part_size: usize,
}

impl LiveArchive {
    /// An archive in `store` with S3-sized parts.
    #[must_use]
    pub fn new(store: Arc<dyn ObjectStore>) -> Self {
        Self::with_part_size(store, PART_SIZE)
    }

    /// An archive with parts of `part_size` bytes (tests use small ones).
    #[must_use]
    pub fn with_part_size(store: Arc<dyn ObjectStore>, part_size: usize) -> Self {
        Self { store, part_size }
    }
}

impl Archive for LiveArchive {
    fn open(&self, cfg: &ArchiveCfg) -> Result<Box<dyn ArchiveSession>, LiveError> {
        let key = format!("live/{}/audio.wav", cfg.file_uuid);
        let path = ObjectPath::parse(&key).map_err(|e| LiveError::Failed(e.to_string()))?;
        let (tx, rx) = mpsc::channel(QUEUE_FRAMES);
        let lost = Arc::new(AtomicBool::new(false));
        let abort = CancellationToken::new();
        let store = Arc::clone(&self.store);
        let part_size = self.part_size;
        let task = tokio::spawn({
            let lost = Arc::clone(&lost);
            let abort = abort.clone();
            async move {
                let upload = store.put_multipart(&path).await;
                let queue = Queue {
                    rx,
                    lost: &lost,
                    abort: &abort,
                };
                pump(upload, part_size, queue, key).await
            }
        });
        Ok(Box::new(Session {
            tx,
            task,
            lost,
            abort,
            next_sample: 0,
        }))
    }
}

struct Session {
    tx: mpsc::Sender<Bytes>,
    task: JoinHandle<ArchiveOutcome>,
    lost: Arc<AtomicBool>,
    /// Cancelled when the session is revoked: the upload is aborted instead of completed.
    abort: CancellationToken,
    next_sample: u64,
}

impl ArchiveSession for Session {
    fn on_frame(&mut self, first_sample: u64, samples: &[i16]) {
        let end = first_sample + samples.len() as u64;
        if end <= self.next_sample {
            return;
        }
        let skip = usize::try_from(self.next_sample.saturating_sub(first_sample)).unwrap_or(0);
        let mut pcm = Vec::with_capacity((samples.len() - skip) * 2);
        // Audio the ring never received (a gap) keeps its place in time as silence.
        if first_sample > self.next_sample {
            let gap = usize::try_from(first_sample - self.next_sample).unwrap_or(usize::MAX);
            pcm.resize(gap.saturating_mul(2).min(MAX_GAP_BYTES), 0);
        }
        for s in &samples[skip..] {
            pcm.extend_from_slice(&s.to_le_bytes());
        }
        self.next_sample = end;
        if self.tx.try_send(Bytes::from(pcm)).is_err() {
            self.lost.store(true, Ordering::Relaxed);
        }
    }

    fn abort(self: Box<Self>) -> Pin<Box<dyn Future<Output = ()> + Send>> {
        let Self {
            tx, task, abort, ..
        } = *self;
        abort.cancel();
        Box::pin(async move {
            drop(tx);
            if let Err(e) = task.await {
                tracing::warn!(error = %e, "live archive task failed while aborting");
            }
        })
    }

    fn finish(self: Box<Self>) -> Pin<Box<dyn Future<Output = ArchiveOutcome> + Send>> {
        let Self { tx, task, .. } = *self;
        Box::pin(async move {
            drop(tx);
            task.await.unwrap_or_else(|e| {
                tracing::warn!(error = %e, "live archive task failed");
                ArchiveOutcome::none()
            })
        })
    }
}

/// A gap longer than this many bytes of silence is not filled (a protocol error ends the session
/// first; this only bounds memory).
const MAX_GAP_BYTES: usize = 16 * 1024 * 1024;

/// The WAV header of 16 kHz mono PCM16 with an open-ended data chunk.
fn header() -> [u8; HEADER_LEN] {
    let mut h = [0_u8; HEADER_LEN];
    let rate = SAMPLE_RATE;
    h[0..4].copy_from_slice(b"RIFF");
    h[4..8].copy_from_slice(&u32::MAX.to_le_bytes());
    h[8..16].copy_from_slice(b"WAVEfmt ");
    h[16..20].copy_from_slice(&16_u32.to_le_bytes());
    h[20..22].copy_from_slice(&1_u16.to_le_bytes());
    h[22..24].copy_from_slice(&1_u16.to_le_bytes());
    h[24..28].copy_from_slice(&rate.to_le_bytes());
    h[28..32].copy_from_slice(&(rate * 2).to_le_bytes());
    h[32..34].copy_from_slice(&2_u16.to_le_bytes());
    h[34..36].copy_from_slice(&16_u16.to_le_bytes());
    h[36..40].copy_from_slice(b"data");
    h[40..44].copy_from_slice(&u32::MAX.to_le_bytes());
    h
}

/// What feeds the uploader: the frames, whether any was lost, and the revocation.
pub(crate) struct Queue<'a> {
    pub(crate) rx: mpsc::Receiver<Bytes>,
    pub(crate) lost: &'a AtomicBool,
    pub(crate) abort: &'a CancellationToken,
}

/// Uploads the header and every queued frame, then completes the upload; on `abort` it aborts
/// the upload instead (`WriteMultipart::abort` stops the parts in flight and calls
/// `MultipartUpload::abort`, which discards the parts already stored).
pub(crate) async fn pump(
    upload: object_store::Result<Box<dyn MultipartUpload>>,
    part_size: usize,
    queue: Queue<'_>,
    key: String,
) -> ArchiveOutcome {
    let Queue {
        mut rx,
        lost,
        abort,
    } = queue;
    let upload = match upload {
        Ok(u) => u,
        Err(e) => {
            tracing::warn!(error = %e, "live archive upload refused; the browser backup is the copy");
            return ArchiveOutcome::none();
        }
    };
    let mut writer = WriteMultipart::new_with_chunk_size(upload, part_size);
    let mut hash = Sha256::new();
    let mut bytes = 0_u64;
    let head = header();
    writer.write(&head);
    hash.update(head);
    bytes += HEADER_LEN as u64;
    loop {
        let frame = tokio::select! {
            biased;
            () = abort.cancelled() => {
                if let Err(e) = writer.abort().await {
                    tracing::warn!(error = %e, "live archive abort failed; the bucket lifecycle rule and the API's orphan sweep remove it");
                }
                return ArchiveOutcome::none();
            }
            frame = rx.recv() => frame,
        };
        let Some(frame) = frame else { break };
        if let Err(e) = writer.wait_for_capacity(PARTS_IN_FLIGHT).await {
            tracing::warn!(error = %e, "live archive part failed; aborting the upload");
            drop(writer.abort().await);
            return ArchiveOutcome::none();
        }
        hash.update(&frame);
        bytes += frame.len() as u64;
        writer.put(frame);
    }
    match writer.finish().await {
        Ok(_) => ArchiveOutcome {
            object_key: key,
            bytes,
            sha256: hash.finalize().iter().map(|b| format!("{b:02x}")).collect(),
            complete: !lost.load(Ordering::Relaxed),
        },
        Err(e) => {
            tracing::warn!(error = %e, "live archive could not be completed");
            ArchiveOutcome::none()
        }
    }
}

#[cfg(test)]
mod tests {
    use std::sync::Mutex;

    use object_store::ObjectStoreExt as _;
    use object_store::memory::InMemory;
    use object_store::{PutPayload, PutResult, UploadPart};

    use super::*;

    #[derive(Debug, Default, Clone)]
    struct Recorded(Arc<Mutex<Vec<usize>>>);

    #[derive(Debug)]
    struct RecordingUpload(Recorded, Box<dyn MultipartUpload>);

    #[async_trait::async_trait]
    impl MultipartUpload for RecordingUpload {
        fn put_part(&mut self, data: PutPayload) -> UploadPart {
            if let Ok(mut sizes) = self.0.0.lock() {
                sizes.push(data.content_length());
            }
            self.1.put_part(data)
        }

        async fn complete(&mut self) -> object_store::Result<PutResult> {
            self.1.complete().await
        }

        async fn abort(&mut self) -> object_store::Result<()> {
            self.1.abort().await
        }
    }

    fn cfg() -> ArchiveCfg {
        ArchiveCfg {
            session_uuid: "s".to_owned(),
            file_uuid: "f".to_owned(),
            session_token: "t".to_owned(),
        }
    }

    #[tokio::test]
    async fn no_part_is_smaller_than_the_chunk_except_the_last() {
        let sizes = Recorded::default();
        let inner = InMemory::new()
            .put_multipart(&ObjectPath::from("k"))
            .await
            .expect("inner upload");
        let (tx, rx) = mpsc::channel(8);
        for _ in 0..3 {
            tx.send(Bytes::from(vec![1_u8; 1000]))
                .await
                .unwrap_or_default();
        }
        drop(tx);
        let lost = AtomicBool::new(false);
        let abort = CancellationToken::new();
        let out = pump(
            Ok(Box::new(RecordingUpload(sizes.clone(), inner))),
            1024,
            Queue {
                rx,
                lost: &lost,
                abort: &abort,
            },
            "k".to_owned(),
        )
        .await;
        let sizes = sizes.0.lock().map(|s| s.clone()).unwrap_or_default();
        assert_eq!(out.bytes, 44 + 3000);
        assert_eq!(sizes.iter().sum::<usize>(), 3044);
        let (last, rest) = sizes.split_last().expect("at least one part");
        assert!(rest.iter().all(|s| *s >= 1024), "{sizes:?}");
        assert!(*last <= 1024 + 1024, "{sizes:?}");
    }

    #[tokio::test]
    async fn the_object_is_the_header_then_the_audio_and_the_hash_matches() {
        let store = Arc::new(InMemory::new());
        let archive = LiveArchive::with_part_size(store.clone(), 64);
        let mut s = archive.open(&cfg()).expect("open");
        s.on_frame(0, &[1, 2, 3]);
        s.on_frame(3, &[4, 5]);
        let out = s.finish().await;
        assert!(out.complete);
        assert_eq!(out.object_key, "live/f/audio.wav");
        let body = store
            .get(&ObjectPath::from("live/f/audio.wav"))
            .await
            .expect("object")
            .bytes()
            .await
            .expect("bytes");
        assert_eq!(body.len() as u64, out.bytes);
        assert_eq!(&body[..4], b"RIFF");
        assert_eq!(&body[40..44], &u32::MAX.to_le_bytes());
        assert_eq!(&body[44..], &[1, 0, 2, 0, 3, 0, 4, 0, 5, 0]);
        let want: String = Sha256::digest(&body)
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect();
        assert_eq!(out.sha256, want);
    }

    #[tokio::test]
    async fn a_repeated_span_is_skipped_and_a_gap_keeps_its_time() {
        let store = Arc::new(InMemory::new());
        let archive = LiveArchive::with_part_size(store.clone(), 64);
        let mut s = archive.open(&cfg()).expect("open");
        s.on_frame(0, &[1, 2]);
        s.on_frame(1, &[2, 3]);
        s.on_frame(5, &[9]);
        drop(s.finish().await);
        let body = store
            .get(&ObjectPath::from("live/f/audio.wav"))
            .await
            .expect("object")
            .bytes()
            .await
            .expect("bytes");
        assert_eq!(&body[44..], &[1, 0, 2, 0, 3, 0, 0, 0, 0, 0, 9, 0]);
    }

    #[tokio::test]
    async fn an_aborted_archive_leaves_no_object() {
        let store = Arc::new(InMemory::new());
        let archive = LiveArchive::with_part_size(store.clone(), 64);
        let mut s = archive.open(&cfg()).expect("open");
        s.on_frame(0, &[1; 100]);
        s.abort().await;
        assert!(
            store
                .head(&ObjectPath::from("live/f/audio.wav"))
                .await
                .is_err(),
            "an aborted upload is never completed"
        );
    }

    #[tokio::test]
    async fn a_full_queue_loses_audio_without_blocking_the_reader() {
        let (tx, _rx) = mpsc::channel(1);
        let lost = Arc::new(AtomicBool::new(false));
        let mut s = Session {
            tx,
            task: tokio::spawn(async { ArchiveOutcome::none() }),
            lost: Arc::clone(&lost),
            abort: CancellationToken::new(),
            next_sample: 0,
        };
        s.on_frame(0, &[1]);
        assert!(!lost.load(Ordering::Relaxed));
        s.on_frame(1, &[2]);
        assert!(lost.load(Ordering::Relaxed));
    }

    const GOLDEN: &str = include_str!("../tests/fixtures/archive_keys_golden.json");

    #[test]
    fn segment_keys_match_the_golden_file_the_python_side_also_tests() {
        let g: serde_json::Value = serde_json::from_str(GOLDEN).expect("golden json");
        assert_eq!(g["parts_root"], PARTS_ROOT);
        assert_eq!(g["segment_extension"], SEGMENT_EXTENSION);
        assert_eq!(g["digits"], SEGMENT_DIGITS);
        assert_eq!(g["sample_rate"], SAMPLE_RATE);
        for c in g["cases"].as_array().expect("cases") {
            let uuid = c["file_uuid"].as_str().expect("uuid");
            let first = c["first_sample"].as_u64().expect("first_sample");
            let key = c["key"].as_str().expect("key");
            assert_eq!(segment_key(uuid, first).as_deref(), Some(key));
            assert_eq!(parse_segment_key(key), Some((uuid, first)));
        }
        let p = &g["prefixes"];
        assert_eq!(
            parts_prefix(p["file_uuid"].as_str().expect("uuid")),
            p["parts"]
        );
        for bad in g["unparseable"].as_array().expect("unparseable") {
            assert_eq!(parse_segment_key(bad.as_str().expect("key")), None, "{bad}");
        }
        assert_eq!(segment_key("u", 10_u64.pow(12)), None);
    }
}
