//! The host PCM store: one file per job, written once, read many times.
//!
//! The decoder always produces s16 at 16 kHz mono. The writer stores s16 or f32 as the job plan
//! says (a consumer that needs the whole recording as `&[f32]` gets an f32 spool it can map with
//! no copy), so there is exactly one host materialisation per job. No code path here builds a
//! whole-recording `Vec`.
//!
//! The file has no name: it is created with `O_TMPFILE` (mode 0600) in the spool directory and
//! disappears when the last handle drops. [`SpoolDir`] bounds the bytes of all spools together
//! and makes a writer wait, bounded, when the budget is spent.

mod map;
mod read;
mod writer;

use std::fs::File;
use std::io;
use std::ops::Range;
use std::os::unix::fs::FileExt as _;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};

use ot_engine_core::AudioSeconds;
use tokio::sync::{OwnedSemaphorePermit, watch};

pub use map::F32Map;
pub use read::{PcmError, PcmRead, Wait, check_range};
pub use writer::{SpoolDir, SpoolError, SpoolReader, SpoolWriter};

/// The decoder's output rate.
pub const SAMPLE_RATE: u32 = 16_000;

/// Samples converted per step when a read changes format; bounds the temporary buffer.
const CONVERT_CHUNK: usize = 16_384;

/// How samples are stored in the spool file.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PcmFormat {
    /// Signed 16-bit, as decoded.
    S16,
    /// 32-bit float, `x / 32768.0`.
    F32,
}

impl PcmFormat {
    /// Bytes per sample on disk.
    pub const fn bytes_per_sample(self) -> u64 {
        match self {
            Self::S16 => 2,
            Self::F32 => 4,
        }
    }
}

/// How far the writer has got.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Mark {
    Open(u64),
    Done(u64),
    Aborted,
}

/// What every handle shares: the file, the format and the budget that is returned on drop.
pub(crate) struct Shared {
    pub(crate) file: File,
    pub(crate) format: PcmFormat,
    pub(crate) samples: AtomicU64,
    pub(crate) permits: Mutex<Option<OwnedSemaphorePermit>>,
    pub(crate) mark: watch::Sender<Mark>,
}

impl Shared {
    pub(crate) fn len(&self) -> u64 {
        self.samples.load(Ordering::Acquire)
    }

    fn check(&self, range: &Range<u64>, out_len: usize) -> io::Result<()> {
        let want = range.end.checked_sub(range.start);
        if want != Some(out_len as u64) || range.end > self.len() {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "range does not match the buffer or the spool length",
            ));
        }
        Ok(())
    }

    /// Reads `range` as f32 into `out`, converting from s16 in bounded steps.
    pub(crate) fn read_f32(&self, range: Range<u64>, out: &mut [f32]) -> io::Result<()> {
        self.check(&range, out.len())?;
        let bps = self.format.bytes_per_sample();
        match self.format {
            PcmFormat::F32 => self
                .file
                .read_exact_at(bytemuck::cast_slice_mut(out), range.start * bps),
            PcmFormat::S16 => {
                let mut buf = vec![0i16; CONVERT_CHUNK.min(out.len())];
                let mut pos = range.start;
                for piece in out.chunks_mut(CONVERT_CHUNK) {
                    let raw = &mut buf[..piece.len()];
                    self.file
                        .read_exact_at(bytemuck::cast_slice_mut(raw), pos * bps)?;
                    for (dst, &src) in piece.iter_mut().zip(raw.iter()) {
                        *dst = f32::from(src) / 32768.0;
                    }
                    pos += piece.len() as u64;
                }
                Ok(())
            }
        }
    }

    /// Reads `range` as s16 into `out`; exact for an f32 spool, because every value came from s16.
    pub(crate) fn read_s16(&self, range: Range<u64>, out: &mut [i16]) -> io::Result<()> {
        self.check(&range, out.len())?;
        let bps = self.format.bytes_per_sample();
        match self.format {
            PcmFormat::S16 => self
                .file
                .read_exact_at(bytemuck::cast_slice_mut(out), range.start * bps),
            PcmFormat::F32 => {
                let mut buf = vec![0f32; CONVERT_CHUNK.min(out.len())];
                let mut pos = range.start;
                for piece in out.chunks_mut(CONVERT_CHUNK) {
                    let raw = &mut buf[..piece.len()];
                    self.file
                        .read_exact_at(bytemuck::cast_slice_mut(raw), pos * bps)?;
                    for (dst, &src) in piece.iter_mut().zip(raw.iter()) {
                        #[expect(
                            clippy::cast_possible_truncation,
                            reason = "the value is an exact s16 / 32768"
                        )]
                        {
                            *dst = (src * 32768.0) as i16;
                        }
                    }
                    pos += piece.len() as u64;
                }
                Ok(())
            }
        }
    }
}

/// A finished spool: immutable, shareable, unlinked when the last clone drops.
#[derive(Clone)]
pub struct PcmSpool {
    pub(crate) shared: Arc<Shared>,
}

impl std::fmt::Debug for PcmSpool {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("PcmSpool").finish_non_exhaustive()
    }
}

impl PcmSpool {
    pub(crate) fn from_shared(shared: Arc<Shared>) -> Self {
        Self { shared }
    }

    /// How the samples are stored.
    pub fn format(&self) -> PcmFormat {
        self.shared.format
    }

    /// Number of samples.
    pub fn len_samples(&self) -> u64 {
        self.shared.len()
    }

    /// Length of the recording.
    #[expect(
        clippy::cast_precision_loss,
        reason = "sample counts stay far below 2^52"
    )]
    pub fn duration(&self) -> AudioSeconds {
        AudioSeconds(self.len_samples() as f64 / f64::from(SAMPLE_RATE))
    }

    /// Reads `range` into `out` as f32 (`x / 32768.0` for an s16 spool).
    ///
    /// # Errors
    /// `InvalidInput` when `out` does not fit `range` or `range` is past the end; I/O errors.
    pub fn read_f32(&self, range: Range<u64>, out: &mut [f32]) -> io::Result<()> {
        self.shared.read_f32(range, out)
    }

    /// Reads `range` into `out` as s16.
    ///
    /// # Errors
    /// As [`read_f32`](Self::read_f32).
    pub fn read_s16(&self, range: Range<u64>, out: &mut [i16]) -> io::Result<()> {
        self.shared.read_s16(range, out)
    }

    /// A zero-copy, file-backed view of the whole recording.
    ///
    /// # Errors
    /// `InvalidInput` unless the spool is f32; I/O errors from the mapping.
    pub fn map_f32(&self) -> io::Result<F32Map> {
        map::map_f32(&self.shared)
    }

    /// Tells the kernel the pages will not be read again. Call when the last consumer is done and
    /// the handle will live on (a job that keeps its spool until it ends).
    pub fn release_pages(&self) {
        // Advice only; a failure leaves the pages cached, which is harmless.
        let _ = rustix::fs::fadvise(&self.shared.file, 0, None, rustix::fs::Advice::DontNeed);
    }
}
