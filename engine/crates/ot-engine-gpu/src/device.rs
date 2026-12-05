//! The device operations staging needs, behind a trait so the pool runs on a fake in tests.
//!
//! [`crate::CudaDevice`] is the real backend; `crate::fake::FakeDevice` the test one. Every
//! method that touches pinned memory or issues a copy takes a [`CopyToken`], which only this
//! crate can create: outside code cannot issue a copy that bypasses [`crate::PinnedPool`] and
//! its metering. Allocating device buffers and reading memory figures need no token.

use crate::GpuError;

/// Which way a pinned block carries data.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Direction {
    /// Host to device. Write-combined: fast for the host to write and the device to read,
    /// very slow for the host to read back.
    Upload,
    /// Device to host. Plain page-locked memory the host reads.
    Download,
}

/// The device side of a copy: `len` bytes starting at `device_offset` of a device buffer;
/// the host side is always the front of a pinned block.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct CopySpan {
    /// Bytes to copy.
    pub len: usize,
    /// Start in the device buffer.
    pub device_offset: usize,
}

/// Permission to touch pinned memory or issue a copy; only this crate creates one.
#[derive(Debug)]
pub struct CopyToken {
    _private: (),
}

impl CopyToken {
    pub(crate) const fn new() -> Self {
        Self { _private: () }
    }
}

/// A device the staging pool copies to and from.
pub trait DeviceBackend: Send + Sync + 'static {
    /// A device allocation.
    type Buffer: Send;
    /// Marks the completion of queued work.
    type Event: Send + Sync;
    /// A page-locked host allocation and whatever orders its reuse.
    type Pinned: Send;

    /// Allocate `bytes` of zeroed device memory.
    ///
    /// # Errors
    ///
    /// The allocation failed.
    fn alloc(&self, bytes: usize) -> Result<Self::Buffer, GpuError>;

    /// Size of a device buffer in bytes.
    fn buffer_len(&self, buffer: &Self::Buffer) -> usize;

    /// Allocate `bytes` of zeroed page-locked host memory for `dir`.
    ///
    /// # Errors
    ///
    /// The allocation failed.
    fn alloc_pinned(
        &self,
        token: CopyToken,
        bytes: usize,
        dir: Direction,
    ) -> Result<Self::Pinned, GpuError>;

    /// Copy `src` into the front of `dst`, after every queued copy from `dst` has finished.
    /// May block on that copy.
    ///
    /// # Errors
    ///
    /// `src` is larger than `dst`, or waiting on the previous copy failed.
    fn write_pinned(
        &self,
        token: CopyToken,
        dst: &mut Self::Pinned,
        src: &[u8],
    ) -> Result<(), GpuError>;

    /// The contents of a download block, after every queued copy into it has finished. May
    /// block on that copy.
    ///
    /// # Errors
    ///
    /// [`GpuError::WriteCombinedRead`] for an upload block; a failed wait.
    fn read_pinned<'a>(
        &self,
        token: CopyToken,
        src: &'a Self::Pinned,
    ) -> Result<&'a [u8], GpuError>;

    /// Queue a copy of the first `span.len` bytes of `src` to `dst` at `span.device_offset`.
    /// Asynchronous: the returned event marks completion.
    ///
    /// # Errors
    ///
    /// [`GpuError::CopyOutOfBounds`]; a failed driver call.
    fn upload(
        &self,
        token: CopyToken,
        src: &Self::Pinned,
        span: CopySpan,
        dst: &mut Self::Buffer,
    ) -> Result<Self::Event, GpuError>;

    /// Queue a copy of `span` of `src` to the front of `dst`. Asynchronous: the returned event
    /// marks completion.
    ///
    /// # Errors
    ///
    /// [`GpuError::CopyOutOfBounds`]; a failed driver call.
    fn download(
        &self,
        token: CopyToken,
        src: &Self::Buffer,
        span: CopySpan,
        dst: &mut Self::Pinned,
    ) -> Result<Self::Event, GpuError>;

    /// Block until `event` has completed.
    ///
    /// # Errors
    ///
    /// The wait failed (a sticky device error).
    fn synchronize(&self, event: &Self::Event) -> Result<(), GpuError>;

    /// Free and total device memory in bytes.
    ///
    /// # Errors
    ///
    /// The driver call failed.
    fn mem_info(&self) -> Result<(u64, u64), GpuError>;
}

/// Checks that `len` bytes at `offset` fit `capacity`.
pub(crate) fn check_fits(len: usize, offset: usize, capacity: usize) -> Result<(), GpuError> {
    match offset.checked_add(len) {
        Some(end) if end <= capacity => Ok(()),
        _ => Err(GpuError::CopyOutOfBounds {
            len,
            offset,
            capacity,
        }),
    }
}
