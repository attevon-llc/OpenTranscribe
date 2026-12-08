//! Pinned staging: the only way the engine copies between host and device.
//!
//! A [`PinnedPool`] allocates a fixed number of page-locked blocks at start. [`PinnedPool::acquire`]
//! is the backpressure point: when every block is out, the producer waits. Upload blocks are
//! write-combined (scriptrs' `HostStaging` pattern, `src/cuda.rs`) and expose only
//! [`PinnedBlock::fill_from`]; the host cannot read them. Download blocks expose
//! [`PinnedBlock::as_slice`] once their copy has landed. Every copy reports to a
//! [`TransferSink`], so the engine counts each one with `memory = pinned`; a pageable
//! engine-issued copy cannot be written, because nothing here takes a host slice to copy from.
//!
//! The direction is part of the type, so reading an upload block does not compile:
//!
//! ```compile_fail
//! use ot_engine_gpu::{DeviceBackend, PinnedPool, Upload};
//! async fn read_back<D: DeviceBackend>(pool: &PinnedPool<D, Upload>) {
//!     if let Ok(block) = pool.acquire().await {
//!         let _ = block.as_slice();
//!     }
//! }
//! ```
//!
//! while the same code over a download pool does:
//!
//! ```
//! use ot_engine_gpu::{DeviceBackend, Download, PinnedPool};
//! async fn read_back<D: DeviceBackend>(pool: &PinnedPool<D, Download>) {
//!     if let Ok(block) = pool.acquire().await {
//!         let _ = block.as_slice();
//!     }
//! }
//! ```

use std::fmt;
use std::marker::PhantomData;
use std::ops::Range;
use std::sync::{Arc, Mutex, PoisonError};

use tokio::sync::{Semaphore, SemaphorePermit};

use crate::GpuError;
use crate::device::{CopySpan, CopyToken, DeviceBackend, Direction};

/// Where each copy is reported. The engine implements it over the core's `TransferMeter`, bound to
/// the job, the transfer kind and the stage of the call site, with `HostMemory::Pinned`.
pub trait TransferSink: Send + Sync {
    /// One copy of `bytes` through pinned memory.
    fn pinned_copy(&self, direction: Direction, bytes: u64);
}

mod sealed {
    pub trait Sealed {}
    impl Sealed for super::Upload {}
    impl Sealed for super::Download {}
}

/// The direction of a pool, at the type level.
pub trait Mode: sealed::Sealed + Send + Sync + 'static {
    /// The same direction as a value.
    const DIRECTION: Direction;
}

/// Host to device, write-combined.
#[derive(Debug)]
pub enum Upload {}

/// Device to host.
#[derive(Debug)]
pub enum Download {}

impl Mode for Upload {
    const DIRECTION: Direction = Direction::Upload;
}

impl Mode for Download {
    const DIRECTION: Direction = Direction::Download;
}

/// A fixed set of pinned blocks of one direction.
pub struct PinnedPool<D: DeviceBackend, M: Mode> {
    dev: Arc<D>,
    free: Mutex<Vec<D::Pinned>>,
    permits: Semaphore,
    block_bytes: usize,
    blocks: usize,
    mode: PhantomData<fn() -> M>,
}

impl<D: DeviceBackend, M: Mode> fmt::Debug for PinnedPool<D, M> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("PinnedPool")
            .field("direction", &M::DIRECTION)
            .field("block_bytes", &self.block_bytes)
            .field("blocks", &self.blocks)
            .field("available", &self.permits.available_permits())
            .finish_non_exhaustive()
    }
}

impl<D: DeviceBackend, M: Mode> PinnedPool<D, M> {
    /// Allocate `blocks` pinned blocks of `block_bytes` each, once.
    ///
    /// # Errors
    ///
    /// [`GpuError::EmptyPool`] for zero blocks or zero-byte blocks; a failed allocation.
    pub fn new(dev: Arc<D>, block_bytes: usize, blocks: usize) -> Result<Self, GpuError> {
        if blocks == 0 || block_bytes == 0 {
            return Err(GpuError::EmptyPool);
        }
        let free = (0..blocks)
            .map(|_| dev.alloc_pinned(CopyToken::new(), block_bytes, M::DIRECTION))
            .collect::<Result<Vec<_>, _>>()?;
        Ok(Self {
            dev,
            free: Mutex::new(free),
            permits: Semaphore::new(blocks),
            block_bytes,
            blocks,
            mode: PhantomData,
        })
    }

    /// Bytes per block.
    pub fn block_bytes(&self) -> usize {
        self.block_bytes
    }

    /// Blocks not in use.
    pub fn available(&self) -> usize {
        self.permits.available_permits()
    }

    /// Take a block, waiting while every block is in use. Cancel-safe: dropping the future
    /// before it completes takes nothing.
    ///
    /// # Errors
    ///
    /// [`GpuError::PoolClosed`] if the pool's semaphore was closed; it never is today.
    pub async fn acquire(&self) -> Result<PinnedBlock<'_, D, M>, GpuError> {
        let permit = self
            .permits
            .acquire()
            .await
            .map_err(|_| GpuError::PoolClosed)?;
        // A permit guarantees a block: permits and free blocks are returned together.
        let pinned = self
            .free
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .pop()
            .ok_or(GpuError::PoolClosed)?;
        Ok(PinnedBlock {
            pool: self,
            pinned: Some(pinned),
            filled: 0,
            _permit: permit,
        })
    }
}

/// A block taken from a [`PinnedPool`]; goes back to the pool when dropped.
///
/// A copy queued from or into it may still be in flight when it is dropped: the next user's
/// [`fill_from`](Self::fill_from) or [`as_slice`](Self::as_slice) waits for it first.
pub struct PinnedBlock<'a, D: DeviceBackend, M: Mode> {
    pool: &'a PinnedPool<D, M>,
    /// `None` only while `drop` hands it back.
    pinned: Option<D::Pinned>,
    filled: usize,
    _permit: SemaphorePermit<'a>,
}

impl<D: DeviceBackend, M: Mode> fmt::Debug for PinnedBlock<'_, D, M> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("PinnedBlock")
            .field("direction", &M::DIRECTION)
            .field("len", &self.filled)
            .finish_non_exhaustive()
    }
}

impl<D: DeviceBackend, M: Mode> Drop for PinnedBlock<'_, D, M> {
    fn drop(&mut self) {
        // The block goes back before the permit (a field, dropped after this) is released.
        if let Some(pinned) = self.pinned.take() {
            self.pool
                .free
                .lock()
                .unwrap_or_else(PoisonError::into_inner)
                .push(pinned);
        }
    }
}

impl<D: DeviceBackend, M: Mode> PinnedBlock<'_, D, M> {
    /// Bytes the block holds.
    pub fn capacity(&self) -> usize {
        self.pool.block_bytes
    }

    /// Bytes of data in the block: what the last fill or download put there.
    pub fn len(&self) -> usize {
        self.filled
    }

    /// Whether the block holds no data.
    pub fn is_empty(&self) -> bool {
        self.filled == 0
    }

    fn parts(&mut self) -> Result<(&D, &mut D::Pinned), GpuError> {
        let pinned = self.pinned.as_mut().ok_or(GpuError::PoolClosed)?;
        Ok((&self.pool.dev, pinned))
    }
}

impl<D: DeviceBackend> PinnedBlock<'_, D, Upload> {
    /// Write `data` to the front of the block, after the block's previous upload has finished
    /// (which may block). Replaces what the block held.
    ///
    /// # Errors
    ///
    /// `data` is larger than the block; waiting on the previous upload failed.
    pub fn fill_from(&mut self, data: &[u8]) -> Result<(), GpuError> {
        let (dev, pinned) = self.parts()?;
        dev.write_pinned(CopyToken::new(), pinned, data)?;
        self.filled = data.len();
        Ok(())
    }

    /// Queue an upload of the block's data to `dst[offset..]`, and report it to `sink`.
    ///
    /// # Errors
    ///
    /// [`GpuError::CopyOutOfBounds`]; a failed driver call. Nothing is reported on error.
    pub fn upload(
        &mut self,
        dst: &mut D::Buffer,
        offset: usize,
        sink: &dyn TransferSink,
    ) -> Result<D::Event, GpuError> {
        let len = self.filled;
        let (dev, pinned) = self.parts()?;
        let span = CopySpan {
            len,
            device_offset: offset,
        };
        let event = dev.upload(CopyToken::new(), pinned, span, dst)?;
        sink.pinned_copy(Direction::Upload, len as u64);
        Ok(event)
    }
}

impl<D: DeviceBackend> PinnedBlock<'_, D, Download> {
    /// Queue a download of `src[range]` into the block, and report it to `sink`.
    ///
    /// # Errors
    ///
    /// [`GpuError::CopyOutOfBounds`]; a failed driver call. Nothing is reported on error.
    pub fn download(
        &mut self,
        src: &D::Buffer,
        range: Range<usize>,
        sink: &dyn TransferSink,
    ) -> Result<D::Event, GpuError> {
        let len = range.len();
        let (dev, pinned) = self.parts()?;
        let span = CopySpan {
            len,
            device_offset: range.start,
        };
        let event = dev.download(CopyToken::new(), src, span, pinned)?;
        self.filled = len;
        sink.pinned_copy(Direction::Download, len as u64);
        Ok(event)
    }

    /// The downloaded bytes, once the download has landed (this may block on it).
    ///
    /// # Errors
    ///
    /// Waiting on the download failed.
    pub fn as_slice(&self) -> Result<&[u8], GpuError> {
        let pinned = self.pinned.as_ref().ok_or(GpuError::PoolClosed)?;
        let bytes = self.pool.dev.read_pinned(CopyToken::new(), pinned)?;
        bytes.get(..self.filled).ok_or(GpuError::CopyOutOfBounds {
            len: self.filled,
            offset: 0,
            capacity: bytes.len(),
        })
    }
}
