//! Device memory: bump arenas handing out typed views, mimizuku's `Arena` on cudakit
//!
//! The engine allocates everything once at load (weights in one arena, every scratch and
//! state buffer in another) and never reallocates, which is what lets a CUDA graph record raw
//! pointers (cudakit guide §6). A [`Buf`] is a typed range of an arena; it implements
//! cudarc's `DevicePtr`/`DevicePtrMut` through [`Bound`] so cudakit's matmul plans take it
//! (guide §5: "Buffers can be any cudarc `DevicePtr` ... through a small wrapper type").
//!
//! Unsafe surface: none here. A `Buf` is only ever created by [`Arena::take`] inside the
//! arena's bounds, and the engine owns its arenas for as long as it owns any `Buf`, so every
//! pointer handed to the driver is live. Kernel launches (in `kernels.rs`) are the unsafe part.

use std::marker::PhantomData;
use std::sync::Arc;

use cudakit::cudarc::driver::{
    CudaSlice, CudaStream, DevicePtr, DevicePtrMut, DeviceRepr, DeviceSlice, SyncOnDrop,
    ValidAsZeroBits, sys::CUdeviceptr,
};

use crate::error::{Error, Result};

/// Every arena offset is a multiple of this (cuBLASLt wants 16; 256 keeps rows aligned)
pub const ALIGN: usize = 256;

/// A typed range of an arena: a device pointer and an element count
#[derive(Debug)]
pub struct Buf<T> {
    ptr: CUdeviceptr,
    len: usize,
    _t: PhantomData<T>,
}

impl<T> Clone for Buf<T> {
    fn clone(&self) -> Self {
        *self
    }
}

impl<T> Copy for Buf<T> {}

impl<T> Buf<T> {
    /// The device address, as a kernel argument
    pub fn ptr(self) -> CUdeviceptr {
        self.ptr
    }

    /// Elements
    pub fn len(self) -> usize {
        self.len
    }

    /// Whether it holds no element
    pub fn is_empty(self) -> bool {
        self.len == 0
    }

    /// Elements `start .. start + len` of this buffer
    ///
    /// # Errors
    ///
    /// When the range is outside the buffer
    pub fn sub(self, start: usize, len: usize) -> Result<Self> {
        if start.checked_add(len).is_none_or(|end| end > self.len) {
            return Err(Error::invalid(format!(
                "view {start}+{len} outside a buffer of {}",
                self.len
            )));
        }
        Ok(Self {
            ptr: self.ptr + (start * size_of::<T>()) as u64,
            len,
            _t: PhantomData,
        })
    }

    /// Bound to a stream, for cudakit's matmul calls
    pub fn on(self, stream: &Arc<CudaStream>) -> Bound<'_, T> {
        Bound { buf: self, stream }
    }
}

/// A [`Buf`] with the stream cudarc's traits ask for
pub struct Bound<'a, T> {
    buf: Buf<T>,
    stream: &'a Arc<CudaStream>,
}

impl<T> DeviceSlice<T> for Bound<'_, T> {
    fn len(&self) -> usize {
        self.buf.len
    }

    fn stream(&self) -> &Arc<CudaStream> {
        self.stream
    }
}

// Every buffer lives on the engine's one stream, so stream order alone orders reads and
// writes; there are no events to wait on (as with cudakit's own captured buffers)
impl<T> DevicePtr<T> for Bound<'_, T> {
    fn device_ptr<'a>(&'a self, _stream: &'a CudaStream) -> (CUdeviceptr, SyncOnDrop<'a>) {
        (self.buf.ptr, SyncOnDrop::Sync(None))
    }
}

impl<T> DevicePtrMut<T> for Bound<'_, T> {
    fn device_ptr_mut<'a>(&'a mut self, _stream: &'a CudaStream) -> (CUdeviceptr, SyncOnDrop<'a>) {
        (self.buf.ptr, SyncOnDrop::Sync(None))
    }
}

/// One device allocation carved into [`Buf`]s
pub struct Arena {
    mem: CudaSlice<u8>,
    base: CUdeviceptr,
    used: usize,
}

impl Arena {
    /// Allocates `bytes`, zeroed
    ///
    /// # Errors
    ///
    /// When the allocation fails
    pub fn new(stream: &Arc<CudaStream>, bytes: usize) -> Result<Self> {
        let mem = stream.alloc_zeros::<u8>(bytes.max(ALIGN)).map_err(cuda)?;
        let base = mem.device_ptr(stream).0;
        Ok(Self { mem, base, used: 0 })
    }

    /// Bytes handed out so far
    pub fn used(&self) -> usize {
        self.used
    }

    /// Capacity in bytes
    pub fn capacity(&self) -> usize {
        self.mem.len()
    }

    /// The next `len` elements, aligned to [`ALIGN`]
    ///
    /// # Errors
    ///
    /// When the arena is full
    pub fn take<T>(&mut self, len: usize) -> Result<Buf<T>> {
        let start = self.used.next_multiple_of(ALIGN);
        let bytes = len * size_of::<T>();
        if start + bytes > self.mem.len() {
            return Err(Error::invalid(format!(
                "arena of {} bytes full: {} more needed",
                self.mem.len(),
                start + bytes - self.mem.len()
            )));
        }
        self.used = start + bytes;
        Ok(Buf {
            ptr: self.base + start as u64,
            len,
            _t: PhantomData,
        })
    }

    /// The next buffer, filled from the host
    ///
    /// # Errors
    ///
    /// When the arena is full or the copy fails
    pub fn upload<T: DeviceRepr + ValidAsZeroBits>(
        &mut self,
        stream: &Arc<CudaStream>,
        host: &[T],
    ) -> Result<Buf<T>> {
        let b = self.take::<T>(host.len())?;
        stream.memcpy_htod(host, &mut b.on(stream)).map_err(cuda)?;
        Ok(b)
    }
}

/// Copies a host slice into an existing buffer of the same length
///
/// # Errors
///
/// When the lengths differ or the copy fails
pub fn write<T: DeviceRepr>(stream: &Arc<CudaStream>, dst: Buf<T>, host: &[T]) -> Result<()> {
    if host.len() != dst.len() {
        return Err(Error::invalid(format!(
            "writing {} elements into a buffer of {}",
            host.len(),
            dst.len()
        )));
    }
    stream.memcpy_htod(host, &mut dst.on(stream)).map_err(cuda)
}

/// Copies a buffer to the host (synchronising the stream)
///
/// # Errors
///
/// When the copy fails
pub fn read<T: DeviceRepr + Default + Clone>(
    stream: &Arc<CudaStream>,
    src: Buf<T>,
) -> Result<Vec<T>> {
    stream.clone_dtoh(&src.on(stream)).map_err(cuda)
}

/// A driver or library error as this crate's
pub fn cuda(e: impl std::fmt::Display) -> Error {
    Error::Gpu(e.to_string())
}
