//! The playback cache: `<root>/<file>/source` and
//! `<root>/<file>/<rkey>/{init.mp4,seg-<n>.m4s}`.
//!
//! It is wiped when it opens (a restart keeps no bytes of a file deleted meanwhile), capped in
//! total size, and swept: a file directory with no active session is evicted when it has had no
//! request for `idle_ttl`, then least recently used first until the cache is under 90 % of its
//! cap. Writes go to `<name>.tmp` and are renamed into place, so a reader never sees half a
//! segment; a rename onto an existing segment is skipped (segments of one rendition key are
//! deterministic, so jobs of different sessions share them).

use std::collections::HashMap;
use std::io;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::Duration;

use tokio::time::Instant;

/// A file id safe to use as a directory name: a UUID (hex digits and hyphens, 32 to 36 long).
#[derive(Debug, Clone, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct FileKey(String);

impl FileKey {
    /// Parses a file or session id; `None` for anything but a UUID's characters.
    #[must_use]
    pub fn parse(s: &str) -> Option<Self> {
        let ok =
            (32..=36).contains(&s.len()) && s.bytes().all(|b| b.is_ascii_hexdigit() || b == b'-');
        ok.then(|| Self(s.to_ascii_lowercase()))
    }

    /// The id.
    #[must_use]
    pub fn as_str(&self) -> &str {
        &self.0
    }
}

#[derive(Debug)]
struct Entry {
    last_access: Instant,
    bytes: u64,
    pins: usize,
}

/// The bounded on-disk cache.
#[derive(Debug)]
pub struct Cache {
    root: PathBuf,
    max_bytes: u64,
    idle_ttl: Duration,
    files: Mutex<HashMap<FileKey, Entry>>,
}

/// The cache's lock was poisoned by a panic elsewhere; its map is still consistent (every update
/// is a single assignment), so it is used as is.
fn lock<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(std::sync::PoisonError::into_inner)
}

impl Cache {
    /// Opens the cache at `root`, deleting everything under it.
    ///
    /// # Errors
    /// The I/O error of the wipe.
    /// Runs once at engine start, before any request, so it uses blocking file calls.
    pub fn open(root: PathBuf, max_bytes: u64, idle_ttl: Duration) -> io::Result<Self> {
        std::fs::create_dir_all(&root)?;
        for entry in std::fs::read_dir(&root)? {
            let entry = entry?;
            if entry.file_type()?.is_dir() {
                std::fs::remove_dir_all(entry.path())?;
            } else {
                std::fs::remove_file(entry.path())?;
            }
        }
        Ok(Self {
            root,
            max_bytes,
            idle_ttl,
            files: Mutex::new(HashMap::new()),
        })
    }

    /// The directory of one file.
    #[must_use]
    pub fn file_dir(&self, file: &FileKey) -> PathBuf {
        self.root.join(file.as_str())
    }

    /// The spooled source of one file.
    #[must_use]
    pub(crate) fn source_path(&self, file: &FileKey) -> PathBuf {
        self.file_dir(file).join("source")
    }

    /// The directory of one rendition of a file.
    #[must_use]
    pub fn rendition_dir(&self, file: &FileKey, rkey: &str) -> PathBuf {
        self.file_dir(file).join(rkey)
    }

    /// Records a request for `file` (its LRU position).
    pub fn touch(&self, file: &FileKey) {
        let mut files = lock(&self.files);
        let entry = files.entry(file.clone()).or_insert_with(|| Entry {
            last_access: Instant::now(),
            bytes: 0,
            pins: 0,
        });
        entry.last_access = Instant::now();
    }

    /// Marks `file` in use by a session: it is never evicted while pinned.
    pub fn pin(&self, file: &FileKey) {
        self.touch(file);
        if let Some(e) = lock(&self.files).get_mut(file) {
            e.pins += 1;
        }
    }

    /// Releases one [`Cache::pin`].
    pub fn unpin(&self, file: &FileKey) {
        if let Some(e) = lock(&self.files).get_mut(file) {
            e.pins = e.pins.saturating_sub(1);
        }
    }

    /// Counts `bytes` written for `file`.
    pub(crate) fn add_bytes(&self, file: &FileKey, bytes: u64) {
        self.touch(file);
        if let Some(e) = lock(&self.files).get_mut(file) {
            e.bytes = e.bytes.saturating_add(bytes);
        }
    }

    /// Bytes in the cache.
    #[must_use]
    pub fn bytes(&self) -> u64 {
        lock(&self.files).values().map(|e| e.bytes).sum()
    }

    /// The cap, bytes.
    #[must_use]
    pub(crate) fn max_bytes(&self) -> u64 {
        self.max_bytes
    }

    /// Writes `bytes` to `path` (in `file`'s directory) through `<path>.tmp` and a rename.
    /// Returns `false`, writing nothing, when `path` already exists.
    ///
    /// # Errors
    /// The I/O error.
    pub async fn write_atomic(
        &self,
        file: &FileKey,
        path: &Path,
        bytes: &[u8],
    ) -> io::Result<bool> {
        if tokio::fs::try_exists(path).await? {
            return Ok(false);
        }
        if let Some(dir) = path.parent() {
            tokio::fs::create_dir_all(dir).await?;
        }
        let mut tmp = path.as_os_str().to_owned();
        tmp.push(".tmp");
        tokio::fs::write(&tmp, bytes).await?;
        tokio::fs::rename(&tmp, path).await?;
        self.add_bytes(file, bytes.len() as u64);
        Ok(true)
    }

    /// Deletes one rendition's directory of `file` (its files are flat) and takes its bytes off
    /// the file's account; absent is not an error.
    ///
    /// # Errors
    /// The I/O error of the removal.
    pub(crate) async fn remove_rendition(&self, file: &FileKey, dir: &Path) -> io::Result<()> {
        let mut freed = 0u64;
        match tokio::fs::read_dir(dir).await {
            Ok(mut entries) => {
                while let Some(entry) = entries.next_entry().await? {
                    freed += entry.metadata().await.map_or(0, |m| m.len());
                }
            }
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(()),
            Err(e) => return Err(e),
        }
        match tokio::fs::remove_dir_all(dir).await {
            Err(e) if e.kind() != io::ErrorKind::NotFound => return Err(e),
            _ => {}
        }
        if let Some(entry) = lock(&self.files).get_mut(file) {
            entry.bytes = entry.bytes.saturating_sub(freed);
        }
        Ok(())
    }

    /// Deletes `file`'s directory; absent is not an error.
    ///
    /// # Errors
    /// The I/O error of the removal.
    pub async fn purge(&self, file: &FileKey) -> io::Result<()> {
        lock(&self.files).remove(file);
        match tokio::fs::remove_dir_all(self.file_dir(file)).await {
            Err(e) if e.kind() != io::ErrorKind::NotFound => Err(e),
            _ => Ok(()),
        }
    }

    /// Evicts unpinned file directories idle for `idle_ttl`, then the least recently used
    /// unpinned ones until the cache is under 90 % of its cap. Returns the evicted files.
    ///
    /// # Errors
    /// The first I/O error of a removal (the files before it are gone).
    pub async fn sweep(&self) -> io::Result<Vec<FileKey>> {
        let victims = self.victims(Instant::now());
        for file in &victims {
            self.purge(file).await?;
        }
        Ok(victims)
    }

    fn victims(&self, now: Instant) -> Vec<FileKey> {
        let files = lock(&self.files);
        let mut idle: Vec<(&FileKey, &Entry)> = files.iter().filter(|(_, e)| e.pins == 0).collect();
        idle.sort_by_key(|(_, e)| e.last_access);
        let mut total: u64 = files.values().map(|e| e.bytes).sum();
        let target = self.max_bytes / 10 * 9;
        let mut out = Vec::new();
        for (file, entry) in idle {
            let expired = now.saturating_duration_since(entry.last_access) >= self.idle_ttl;
            if expired || total > target {
                total = total.saturating_sub(entry.bytes);
                out.push(file.clone());
            }
        }
        out
    }
}
