//! Page-locked host staging: every copy the lane makes on its hot path (a check's state, a
//! finished group, an admission's rows, an alignment, an encoder batch's features) goes through
//! a [`Staging`] buffer allocated once, so the driver DMAs straight from or into it instead of
//! bouncing through its own pinned buffer, and the copy is queued on the stream rather than
//! blocking the thread (CUDA C++ Programming Guide, "Asynchronous Concurrent Execution" and
//! "Page-Locked Host Memory"). The pattern is scriptrs' `HostStaging` (`src/cuda.rs`) and the
//! engine's `ot-engine-gpu` `staging.rs`: upload buffers are write-combined, download buffers are
//! not, and an event recorded after each queued copy is what the host waits on before it touches
//! the buffer again (cudarc 0.19 `driver::safe`: `CudaContext::alloc_pinned_with_flags`,
//! `PinnedHostSlice`, `CudaEvent`).
//!
//! The lane's buffers are `i32`, `u32` and `f32`; a packed record carries them all as 32-bit
//! words ([`words`], [`words_mut`]), copied device to device into one staging range and crossing
//! PCIe once.

use std::sync::Arc;

use cudakit::cudarc::driver::sys::CU_MEMHOSTALLOC_WRITECOMBINED;
use cudakit::cudarc::driver::{
    CudaEvent, CudaStream, CudaView, CudaViewMut, DeviceRepr, PinnedHostSlice, ValidAsZeroBits,
};

use super::DeviceError;

/// Which way a staging buffer copies.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Way {
    /// Host to device: write-combined, the host only writes it.
    Upload,
    /// Device to host.
    Download,
}

/// A page-locked buffer of `len` values and the event of its last queued copy. Dropping it waits
/// for that copy before the memory is freed.
#[derive(Debug)]
pub struct Staging<T> {
    buffer: PinnedHostSlice<T>,
    done: CudaEvent,
}

impl<T: DeviceRepr + ValidAsZeroBits> Staging<T> {
    /// A zeroed buffer of `len` values (at least one).
    ///
    /// # Errors
    ///
    /// The driver's error when the allocation fails.
    pub fn new(stream: &Arc<CudaStream>, len: usize, way: Way) -> Result<Self, DeviceError> {
        let len = len.max(1);
        let flags = match way {
            Way::Upload => CU_MEMHOSTALLOC_WRITECOMBINED,
            Way::Download => 0,
        };
        let context = stream.context();
        // SAFETY: the memory is zeroed below before anything reads it, and all-zero bytes are a
        // valid `T` (`ValidAsZeroBits`).
        let mut buffer = unsafe { context.alloc_pinned_with_flags::<T>(len, flags) }?;
        let done = context.new_event(None)?;
        // SAFETY: the pointer covers `len` values of the fresh allocation, nothing else refers to
        // it, and all-zero bytes are a valid `T`.
        unsafe { std::ptr::write_bytes(buffer.as_mut_ptr()?, 0, len) };
        Ok(Self { buffer, done })
    }

    /// Values the buffer holds.
    #[must_use]
    pub fn len(&self) -> usize {
        self.buffer.len()
    }

    /// Whether it holds none (never: [`Self::new`] allocates at least one).
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.buffer.len() == 0
    }

    /// The buffer for the host to fill, once every queued copy from it is done.
    ///
    /// # Errors
    ///
    /// The driver's error when the wait fails.
    pub fn write(&mut self) -> Result<&mut [T], DeviceError> {
        self.done.synchronize()?;
        Ok(self.buffer.as_mut_slice()?)
    }

    /// The buffer for the host to read, once every queued copy into it is done.
    ///
    /// # Errors
    ///
    /// The driver's error when the wait fails.
    pub fn read(&self) -> Result<&[T], DeviceError> {
        self.done.synchronize()?;
        Ok(self.buffer.as_slice()?)
    }

    /// Queues a copy of the buffer's values from `start` on into `device` (`device.len()` of
    /// them).
    ///
    /// # Errors
    ///
    /// [`DeviceError::Shape`] when the range runs past the buffer; the driver's error.
    pub fn upload(
        &mut self,
        stream: &Arc<CudaStream>,
        start: usize,
        device: &mut CudaViewMut<'_, T>,
    ) -> Result<(), DeviceError> {
        let end = self.check(start + device.len())?;
        let host = &self.buffer.as_slice()?[start..end];
        stream.memcpy_htod(host, device)?;
        Ok(self.done.record(stream)?)
    }

    /// Queues a copy of `device` into the front of the buffer.
    ///
    /// # Errors
    ///
    /// [`DeviceError::Shape`] when `device` is longer than the buffer; the driver's error.
    pub fn download(
        &mut self,
        stream: &Arc<CudaStream>,
        device: &CudaView<'_, T>,
    ) -> Result<(), DeviceError> {
        let n = self.check(device.len())?;
        let host = &mut self.buffer.as_mut_slice()?[..n];
        stream.memcpy_dtoh(device, host)?;
        Ok(self.done.record(stream)?)
    }

    fn check(&self, n: usize) -> Result<usize, DeviceError> {
        if n > self.buffer.len() {
            return Err(DeviceError::Shape(format!(
                "a copy of {n} values through a staging buffer of {}",
                self.buffer.len()
            )));
        }
        Ok(n)
    }
}

impl<T> Drop for Staging<T> {
    fn drop(&mut self) {
        // Runs before the fields drop, so before `buffer` is freed. A copy still queued reads
        // or writes that page-locked memory, and nothing else waits for it: cudarc 0.19.10 gives
        // a copy through a plain slice no event of the buffer's own (`HostSlice for [T]` answers
        // `SyncOnDrop::Sync(None)`), so `PinnedHostSlice::drop` waits on an event that was never
        // recorded and then calls `cuMemFreeHost`, which the CUDA documentation does not say
        // waits for the copy. `done` is recorded after every queued copy. A failed wait means the
        // context has failed, and a Drop cannot return the error, so it is logged.
        if let Err(error) = self.done.synchronize() {
            tracing::warn!(
                %error,
                "waiting for a staging buffer's last copy failed before the buffer was freed"
            );
        }
    }
}

/// A view of 32-bit `i32` or `f32` values as the words a packed record carries.
///
/// # Errors
///
/// [`DeviceError::Shape`] never in practice: the view's bytes always hold its own length in
/// words.
pub fn words<'a, T: Word>(view: &'a CudaView<'a, T>) -> Result<CudaView<'a, u32>, DeviceError> {
    // SAFETY: `T` is a 32-bit plain value type (`Word` is sealed to `i32`, `u32` and `f32`),
    // so the view's bytes are exactly `len` aligned `u32`s and every bit pattern is a valid
    // `u32`; `transmute` checks the length against the view's bytes, so the new view stays in
    // the same allocation and borrow.
    unsafe { view.transmute::<u32>(view.len()) }
        .ok_or_else(|| DeviceError::Shape("a 32-bit view that does not hold its words".into()))
}

/// [`words`] for a view the copy writes.
///
/// # Errors
///
/// As [`words`].
pub fn words_mut<'a, T: Word>(
    view: &'a mut CudaViewMut<'a, T>,
) -> Result<CudaViewMut<'a, u32>, DeviceError> {
    let len = view.len();
    // SAFETY: as in `words`: `T` is 32 bits wide, aligned as `u32`, and any word written is a
    // valid `T` (`i32`, `u32` or `f32` bits); the length is checked against the view's bytes.
    unsafe { view.transmute_mut::<u32>(len) }
        .ok_or_else(|| DeviceError::Shape("a 32-bit view that does not hold its words".into()))
}

mod sealed {
    pub trait Sealed {}
    impl Sealed for i32 {}
    impl Sealed for u32 {}
    impl Sealed for f32 {}
}

/// A 32-bit value a packed record carries as its bits.
pub trait Word: sealed::Sealed + DeviceRepr + Copy {
    /// The value's bits.
    fn to_word(self) -> u32;
    /// The value of `bits`.
    fn from_word(bits: u32) -> Self;
}

impl Word for i32 {
    fn to_word(self) -> u32 {
        u32::from_ne_bytes(self.to_ne_bytes())
    }
    fn from_word(bits: u32) -> Self {
        Self::from_ne_bytes(bits.to_ne_bytes())
    }
}

impl Word for u32 {
    fn to_word(self) -> u32 {
        self
    }
    fn from_word(bits: u32) -> Self {
        bits
    }
}

impl Word for f32 {
    fn to_word(self) -> u32 {
        self.to_bits()
    }
    fn from_word(bits: u32) -> Self {
        Self::from_bits(bits)
    }
}
