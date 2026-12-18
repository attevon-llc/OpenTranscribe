//! Writing a spool: the directory budget, the writer and the following reader.

use std::fs::{File, Permissions};
use std::io;
use std::os::unix::fs::{FileExt as _, PermissionsExt as _};
use std::path::PathBuf;
use std::sync::atomic::Ordering;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use tokio::sync::{Semaphore, watch};

use super::{Mark, PcmFormat, PcmSpool, Shared};

/// Budget is counted in blocks of this many bytes (a semaphore permit is one block).
const BUDGET_UNIT: u64 = 4096;

/// Why a spool could not be written.
#[derive(Debug, thiserror::Error)]
pub enum SpoolError {
    /// The file could not be created or written.
    #[error("spool I/O: {0}")]
    Io(#[from] io::Error),
    /// The directory budget stayed spent for the whole wait.
    #[error("spool budget stayed exhausted")]
    BudgetTimeout,
    /// The job would need more than the whole budget on its own.
    #[error("recording does not fit the spool budget")]
    TooLarge,
}

/// The spool directory and the byte budget shared by every spool in it.
#[derive(Debug, Clone)]
pub struct SpoolDir {
    dir: PathBuf,
    budget: Arc<Semaphore>,
    max_units: u64,
    wait: Duration,
}

impl SpoolDir {
    /// A directory holding at most `max_bytes` of spools; a writer waits up to `wait` for room.
    pub fn new(dir: PathBuf, max_bytes: u64, wait: Duration) -> Self {
        let units = (max_bytes / BUDGET_UNIT).min(Semaphore::MAX_PERMITS as u64);
        Self {
            dir,
            budget: Arc::new(Semaphore::new(usize::try_from(units).unwrap_or(usize::MAX))),
            max_units: units,
            wait,
        }
    }

    /// Bytes of budget not yet taken by a spool.
    pub fn available_bytes(&self) -> u64 {
        self.budget.available_permits() as u64 * BUDGET_UNIT
    }

    /// Creates an anonymous spool file and its writer.
    ///
    /// # Errors
    /// [`SpoolError::Io`] when the file cannot be created.
    pub fn writer(&self, format: PcmFormat) -> Result<SpoolWriter, SpoolError> {
        let file = tempfile::tempfile_in(&self.dir)?;
        // Set explicitly: the mode the O_TMPFILE path gives follows the umask (0664 measured).
        file.set_permissions(Permissions::from_mode(0o600))?;
        let (mark, _) = watch::channel(Mark::Open(0));
        let shared = Arc::new(Shared {
            file,
            format,
            samples: 0.into(),
            permits: Mutex::new(None),
            mark,
        });
        Ok(SpoolWriter {
            shared,
            dir: self.clone(),
            charged_units: 0,
            finished: false,
        })
    }
}

/// Appends decoded s16 blocks, converting to the spool's format.
pub struct SpoolWriter {
    shared: Arc<Shared>,
    dir: SpoolDir,
    charged_units: u64,
    finished: bool,
}

impl std::fmt::Debug for SpoolWriter {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("SpoolWriter")
            .field("charged_units", &self.charged_units)
            .field("finished", &self.finished)
            .finish_non_exhaustive()
    }
}

impl SpoolWriter {
    /// Samples written so far.
    pub(crate) fn len_samples(&self) -> u64 {
        self.shared.len()
    }

    /// A reader that follows this writer's watermark.
    pub fn reader(&self) -> SpoolReader {
        SpoolReader {
            shared: Arc::clone(&self.shared),
            rx: self.shared.mark.subscribe(),
            pos: 0,
        }
    }

    /// Appends one block. Waits (bounded) when the directory budget is spent.
    ///
    /// # Errors
    /// [`SpoolError::BudgetTimeout`] after the wait, [`SpoolError::Io`] on a write failure.
    pub async fn append(&mut self, block: &[i16]) -> Result<(), SpoolError> {
        if block.is_empty() {
            return Ok(());
        }
        let bytes = match self.shared.format {
            PcmFormat::S16 => bytemuck::cast_slice(block).to_vec(),
            PcmFormat::F32 => {
                let floats: Vec<f32> = block.iter().map(|&s| f32::from(s) / 32768.0).collect();
                bytemuck::cast_slice(&floats).to_vec()
            }
        };
        self.charge(bytes.len() as u64).await?;
        let at = self.shared.len() * self.shared.format.bytes_per_sample();
        let file: Arc<Shared> = Arc::clone(&self.shared);
        tokio::task::spawn_blocking(move || write_all_at(&file.file, &bytes, at))
            .await
            .map_err(io::Error::other)??;
        let total = self
            .shared
            .samples
            .fetch_add(block.len() as u64, Ordering::AcqRel)
            + block.len() as u64;
        self.shared.mark.send_replace(Mark::Open(total));
        Ok(())
    }

    /// Takes budget for the bytes this file will hold after `extra` more bytes.
    async fn charge(&mut self, extra: u64) -> Result<(), SpoolError> {
        let held = self.shared.len() * self.shared.format.bytes_per_sample() + extra;
        let need_units = held.div_ceil(BUDGET_UNIT);
        if need_units > self.dir.max_units {
            return Err(SpoolError::TooLarge);
        }
        let more = need_units.saturating_sub(self.charged_units);
        if more == 0 {
            return Ok(());
        }
        let more = u32::try_from(more).map_err(|_| SpoolError::TooLarge)?;
        let permit = tokio::time::timeout(
            self.dir.wait,
            Arc::clone(&self.dir.budget).acquire_many_owned(more),
        )
        .await
        .map_err(|_| SpoolError::BudgetTimeout)?
        .map_err(|_| SpoolError::BudgetTimeout)?;
        self.charged_units = need_units;
        let mut slot = self
            .shared
            .permits
            .lock()
            .map_err(|_| io::Error::other("spool permit lock poisoned"))?;
        match slot.as_mut() {
            Some(existing) => existing.merge(permit),
            None => *slot = Some(permit),
        }
        Ok(())
    }

    /// Ends the recording and returns the immutable spool.
    pub fn finish(mut self) -> PcmSpool {
        self.finished = true;
        self.shared.mark.send_replace(Mark::Done(self.shared.len()));
        PcmSpool::from_shared(Arc::clone(&self.shared))
    }
}

impl Drop for SpoolWriter {
    fn drop(&mut self) {
        if !self.finished {
            self.shared.mark.send_replace(Mark::Aborted);
        }
    }
}

fn write_all_at(file: &File, bytes: &[u8], at: u64) -> io::Result<()> {
    file.write_all_at(bytes, at)
}

/// Reads samples as the writer produces them; ends when the writer finishes.
pub struct SpoolReader {
    pub(super) shared: Arc<Shared>,
    pub(super) rx: watch::Receiver<Mark>,
    pos: u64,
}

impl std::fmt::Debug for SpoolReader {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("SpoolReader")
            .field("pos", &self.pos)
            .finish_non_exhaustive()
    }
}

impl SpoolReader {
    /// Fills `out` from the current position with what is available, waiting for the writer when
    /// nothing is. Returns the number of samples read; `0` means the recording ended.
    ///
    /// # Errors
    /// `BrokenPipe` when the writer was dropped before it finished; I/O errors.
    pub async fn next_f32(&mut self, out: &mut [f32]) -> io::Result<usize> {
        if out.is_empty() {
            return Ok(0);
        }
        loop {
            let (written, done) = match *self.rx.borrow_and_update() {
                Mark::Open(n) => (n, false),
                Mark::Done(n) => (n, true),
                Mark::Aborted => {
                    return Err(io::Error::new(
                        io::ErrorKind::BrokenPipe,
                        "the spool writer was dropped",
                    ));
                }
            };
            if written > self.pos {
                let n = usize::try_from(written - self.pos)
                    .unwrap_or(usize::MAX)
                    .min(out.len());
                self.shared
                    .read_f32(self.pos..self.pos + n as u64, &mut out[..n])?;
                self.pos += n as u64;
                return Ok(n);
            }
            if done {
                return Ok(0);
            }
            self.rx.changed().await.map_err(|_| {
                io::Error::new(io::ErrorKind::BrokenPipe, "the spool writer was dropped")
            })?;
        }
    }
}

#[cfg(test)]
mod tests {
    use std::os::unix::fs::MetadataExt as _;

    use super::*;

    #[test]
    fn the_spool_file_is_mode_0600() {
        let tmp = tempfile::tempdir().unwrap();
        let dir = SpoolDir::new(tmp.path().to_path_buf(), 1 << 20, Duration::from_millis(10));
        let writer = dir.writer(PcmFormat::S16).unwrap();
        assert_eq!(writer.shared.file.metadata().unwrap().mode() & 0o777, 0o600);
    }
}
