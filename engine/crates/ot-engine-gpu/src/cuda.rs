//! The real [`DeviceBackend`]: the CUDA driver through `cudakit::cudarc` (cudarc 0.19.10).
//!
//! The device is opened on its **primary** context (`CudaContext::new`), the one cudakit, and
//! so speakrs and scriptrs, retain: one context per process. Copies run
//! on a stream of our own. Pinned blocks follow scriptrs' `HostStaging` (`src/cuda.rs`): each
//! keeps its own `done` event, recorded after every copy, and the host waits on it before it
//! touches the block again, because cudarc records a pinned slice's own event only while it
//! manages stream synchronisation, which cudakit turns off during graph capture.

use std::sync::Arc;

use cudakit::cudarc::driver::sys::{CU_MEMHOSTALLOC_WRITECOMBINED, CUdevice_attribute};
use cudakit::cudarc::driver::{
    CudaContext, CudaEvent, CudaSlice, CudaStream, DevicePtr, DevicePtrMut, DriverError, HostSlice,
    PinnedHostSlice, result, sys,
};

use crate::card::{CudaCard, CudaIdentity, PciAddress};
use crate::device::{CopySpan, CopyToken, DeviceBackend, Direction, check_fits};
use crate::nvml::format_cuda_uuid;
use crate::select::SelectedDevice;
use crate::{GpuError, PoolStats, VramProbe};

/// Maps a driver error to [`GpuError::Driver`] naming `call`.
pub(crate) fn driver(call: &'static str) -> impl FnOnce(DriverError) -> GpuError {
    move |e| GpuError::Driver {
        call,
        message: e.to_string(),
    }
}

/// Reads an ordinal's PCI address, UUID and name from the CUDA driver. It initialises the
/// driver (`cuInit`) and creates no context, so reading a card is not using it.
#[derive(Debug, Clone, Copy, Default)]
pub struct DriverIdentity;

impl CudaIdentity for DriverIdentity {
    fn card(&self, ordinal: u32) -> Result<CudaCard, GpuError> {
        result::init().map_err(driver("cuInit"))?;
        let visible = result::device::get_count().map_err(driver("cuDeviceGetCount"))?;
        let visible = u32::try_from(visible).unwrap_or(0);
        let index = i32::try_from(ordinal)
            .ok()
            .filter(|_| ordinal < visible)
            .ok_or(GpuError::NoDevice { ordinal, visible })?;
        let dev = result::device::get(index).map_err(driver("cuDeviceGet"))?;
        let attribute = |attribute: CUdevice_attribute| -> Result<u32, GpuError> {
            // SAFETY: `dev` was returned by `cuDeviceGet` above.
            let value = unsafe { result::device::get_attribute(dev, attribute) }
                .map_err(driver("cuDeviceGetAttribute"))?;
            u32::try_from(value).map_err(|_| GpuError::Driver {
                call: "cuDeviceGetAttribute",
                message: format!("{attribute:?} is {value}"),
            })
        };
        let pci = PciAddress {
            domain: attribute(CUdevice_attribute::CU_DEVICE_ATTRIBUTE_PCI_DOMAIN_ID)?,
            bus: attribute(CUdevice_attribute::CU_DEVICE_ATTRIBUTE_PCI_BUS_ID)?,
            device: attribute(CUdevice_attribute::CU_DEVICE_ATTRIBUTE_PCI_DEVICE_ID)?,
        };
        let uuid = result::device::get_uuid(dev).map_err(driver("cuDeviceGetUuid"))?;
        Ok(CudaCard {
            pci,
            uuid: format_cuda_uuid(uuid.bytes.map(|b| b.to_ne_bytes()[0])),
            name: result::device::get_name(dev).map_err(driver("cuDeviceGetName"))?,
            sm_count: attribute(CUdevice_attribute::CU_DEVICE_ATTRIBUTE_MULTIPROCESSOR_COUNT)?,
        })
    }
}

/// Fails unless the context's device has the UUID selection proved.
pub(crate) fn check_opened(
    context: &CudaContext,
    selected: &SelectedDevice,
) -> Result<(), GpuError> {
    let uuid = context.uuid().map_err(driver("cuDeviceGetUuid"))?;
    let uuid = format_cuda_uuid(uuid.bytes.map(|b| b.to_ne_bytes()[0]));
    if uuid.eq_ignore_ascii_case(&selected.card().uuid) {
        return Ok(());
    }
    Err(GpuError::CardMismatch {
        ordinal: selected.ordinal(),
        expected: selected.card().to_string(),
        actual: format!("the card {uuid}"),
        hint: "; the device numbering changed between selection and open".to_owned(),
    })
}

/// One CUDA device and the stream the engine's own copies run on.
#[derive(Debug)]
pub struct CudaDevice {
    context: Arc<CudaContext>,
    stream: Arc<CudaStream>,
}

/// A pinned block of a [`CudaDevice`].
#[derive(Debug)]
pub struct CudaPinned {
    buffer: PinnedHostSlice<u8>,
    /// Recorded after each queued copy; the host waits on it before touching `buffer`.
    done: CudaEvent,
    dir: Direction,
}

impl Drop for CudaPinned {
    fn drop(&mut self) {
        // A copy still queued would read or write the memory freed next.
        let _ = self.done.synchronize();
    }
}

impl CudaDevice {
    /// Open the selected device on its primary context and create a copy stream.
    ///
    /// # Errors
    ///
    /// [`GpuError::NoDevice`] when the ordinal is not visible; [`GpuError::CardMismatch`] when
    /// the device opened is not the card selection proved; a failed driver call.
    pub fn open(selected: &SelectedDevice) -> Result<Self, GpuError> {
        let ordinal = selected.ordinal();
        let visible = CudaContext::device_count().map_err(driver("cuDeviceGetCount"))?;
        let visible = u32::try_from(visible).unwrap_or(0);
        if ordinal >= visible {
            return Err(GpuError::NoDevice { ordinal, visible });
        }
        let index =
            usize::try_from(ordinal).map_err(|_| GpuError::NoDevice { ordinal, visible })?;
        let context = CudaContext::new(index).map_err(driver("cuDevicePrimaryCtxRetain"))?;
        check_opened(&context, selected)?;
        let stream = context.new_stream().map_err(driver("cuStreamCreate"))?;
        Ok(Self { context, stream })
    }

    /// The device UUID in NVML's form, to match it with [`crate::GpuIdentity::query`].
    ///
    /// # Errors
    ///
    /// The driver call failed.
    pub fn uuid(&self) -> Result<String, GpuError> {
        let uuid = self.context.uuid().map_err(driver("cuDeviceGetUuid"))?;
        Ok(format_cuda_uuid(uuid.bytes.map(|b| b.to_ne_bytes()[0])))
    }

    /// The valid stream priority range as (least, greatest); lower numbers are higher
    /// priority. Recorded in `/healthz`; whether the engine uses it is S5's finding.
    ///
    /// # Errors
    ///
    /// The driver call failed.
    pub fn stream_priority_range(&self) -> Result<(i32, i32), GpuError> {
        self.context
            .bind_to_thread()
            .map_err(driver("cuCtxSetCurrent"))?;
        result::stream::get_priority_range().map_err(driver("cuCtxGetStreamPriorityRange"))
    }

    /// The primary context, for code that launches work on this device.
    #[cfg(feature = "kernels-sm75")]
    pub(crate) fn context(&self) -> &Arc<CudaContext> {
        &self.context
    }

    /// The stream the engine's copies run on.
    #[cfg(feature = "kernels-sm75")]
    pub(crate) fn stream(&self) -> &Arc<CudaStream> {
        &self.stream
    }
}

impl CudaDevice {
    /// The device's default memory pool, or `None` when the device has no stream-ordered
    /// allocator (cudarc then allocates with `cuMemAlloc`, which keeps nothing back).
    fn default_pool(&self) -> Result<Option<sys::CUmemoryPool>, GpuError> {
        if !self.context.has_async_alloc() {
            return Ok(None);
        }
        // SAFETY: the device handle is the one the context was opened on.
        unsafe { result::device::get_default_mem_pool(self.context.cu_device()) }
            .map(Some)
            .map_err(driver("cuDeviceGetDefaultMemPool"))
    }

    fn pool_attribute(
        pool: sys::CUmemoryPool,
        attribute: sys::CUmemPool_attribute,
    ) -> Result<u64, GpuError> {
        let mut value: u64 = 0;
        // SAFETY: the byte-count attributes read here are `cuuint64_t` (the driver API's
        // `cuMemPoolGetAttribute`), and `value` is one.
        unsafe { result::mem_pool::get_attribute(pool, attribute, (&raw mut value).cast()) }
            .map_err(driver("cuMemPoolGetAttribute"))?;
        Ok(value)
    }

    fn pool_stats(&self) -> Result<Option<PoolStats>, GpuError> {
        use sys::CUmemPool_attribute_enum::{
            CU_MEMPOOL_ATTR_RESERVED_MEM_CURRENT, CU_MEMPOOL_ATTR_USED_MEM_CURRENT,
            CU_MEMPOOL_ATTR_USED_MEM_HIGH,
        };
        let Some(pool) = self.default_pool()? else {
            return Ok(None);
        };
        Ok(Some(PoolStats {
            used_bytes: Self::pool_attribute(pool, CU_MEMPOOL_ATTR_USED_MEM_CURRENT)?,
            used_high_bytes: Self::pool_attribute(pool, CU_MEMPOOL_ATTR_USED_MEM_HIGH)?,
            reserved_bytes: Self::pool_attribute(pool, CU_MEMPOOL_ATTR_RESERVED_MEM_CURRENT)?,
        }))
    }
}

impl VramProbe for CudaDevice {
    fn mem_info(&self) -> Result<(u64, u64), GpuError> {
        DeviceBackend::mem_info(self)
    }

    fn pool(&self) -> Option<PoolStats> {
        self.pool_stats().ok().flatten()
    }

    /// `cuMemPoolTrimTo(pool, 0)` and `cuDeviceGraphMemTrim`. The default pool's release
    /// threshold is 0, but the driver returns freed blocks only "on the next call to stream,
    /// event or context synchronize" (driver API, `CU_MEMPOOL_ATTR_RELEASE_THRESHOLD`); an
    /// unloaded model's frees (`cuMemFreeAsync` from its slices' drops) are followed by no
    /// synchronise while the card is otherwise idle, so the process kept them (3.1 GB after
    /// the idle reaper unloaded three models, 2026-12-08). Trimming is not a synchronising
    /// call: blocks whose frees the device has not reached yet stay in the pool and go at
    /// the next trim (the idle reaper trims on every tick).
    fn release_unused(&self) -> Result<u64, GpuError> {
        let Some(pool) = self.default_pool()? else {
            return Ok(0);
        };
        let reserved = |pool| {
            Self::pool_attribute(
                pool,
                sys::CUmemPool_attribute_enum::CU_MEMPOOL_ATTR_RESERVED_MEM_CURRENT,
            )
        };
        let before = reserved(pool)?;
        self.context
            .bind_to_thread()
            .map_err(driver("cuCtxSetCurrent"))?;
        // SAFETY: `pool` is the device's default pool, which lives as long as the device.
        unsafe { result::mem_pool::trim_to(pool, 0) }.map_err(driver("cuMemPoolTrimTo"))?;
        // SAFETY: the device handle is the one the context was opened on.
        unsafe { sys::cuDeviceGraphMemTrim(self.context.cu_device()) }
            .result()
            .map_err(driver("cuDeviceGraphMemTrim"))?;
        Ok(before.saturating_sub(reserved(pool)?))
    }
}

impl DeviceBackend for CudaDevice {
    type Buffer = CudaSlice<u8>;
    type Event = CudaEvent;
    type Pinned = CudaPinned;

    fn alloc(&self, bytes: usize) -> Result<CudaSlice<u8>, GpuError> {
        self.stream
            .alloc_zeros::<u8>(bytes)
            .map_err(driver("cuMemAllocAsync"))
    }

    fn buffer_len(&self, buffer: &CudaSlice<u8>) -> usize {
        buffer.len()
    }

    fn alloc_pinned(
        &self,
        _token: CopyToken,
        bytes: usize,
        dir: Direction,
    ) -> Result<CudaPinned, GpuError> {
        let flags = match dir {
            Direction::Upload => CU_MEMHOSTALLOC_WRITECOMBINED,
            Direction::Download => 0,
        };
        // SAFETY: the allocation is uninitialised; it is zeroed below before anything reads
        // it or hands it out, and all-zero bytes are a valid `u8`.
        let mut buffer = unsafe { self.context.alloc_pinned_with_flags::<u8>(bytes, flags) }
            .map_err(driver("cuMemHostAlloc"))?;
        let done = self
            .context
            .new_event(None)
            .map_err(driver("cuEventCreate"))?;
        let ptr = buffer.as_mut_ptr().map_err(driver("cuEventSynchronize"))?;
        // SAFETY: `ptr` covers `bytes` bytes of the fresh allocation, which nothing else
        // refers to yet.
        unsafe { std::ptr::write_bytes(ptr, 0, bytes) };
        Ok(CudaPinned { buffer, done, dir })
    }

    fn write_pinned(
        &self,
        _token: CopyToken,
        dst: &mut CudaPinned,
        src: &[u8],
    ) -> Result<(), GpuError> {
        check_fits(src.len(), 0, dst.buffer.len())?;
        dst.done
            .synchronize()
            .map_err(driver("cuEventSynchronize"))?;
        let bytes = dst
            .buffer
            .as_mut_slice()
            .map_err(driver("cuEventSynchronize"))?;
        // Writes only: write-combined memory is fast to write and slow to read.
        bytes[..src.len()].copy_from_slice(src);
        Ok(())
    }

    fn read_pinned<'a>(
        &self,
        _token: CopyToken,
        src: &'a CudaPinned,
    ) -> Result<&'a [u8], GpuError> {
        if src.dir == Direction::Upload {
            return Err(GpuError::WriteCombinedRead);
        }
        src.done
            .synchronize()
            .map_err(driver("cuEventSynchronize"))?;
        src.buffer.as_slice().map_err(driver("cuEventSynchronize"))
    }

    fn upload(
        &self,
        _token: CopyToken,
        src: &CudaPinned,
        span: CopySpan,
        dst: &mut CudaSlice<u8>,
    ) -> Result<CudaEvent, GpuError> {
        let CopySpan {
            len,
            device_offset: offset,
        } = span;
        check_fits(len, 0, src.buffer.len())?;
        let dst_len = dst.len();
        check_fits(len, offset, dst_len)?;
        let stream = &self.stream;
        let mut view =
            dst.try_slice_mut(offset..offset + len)
                .ok_or(GpuError::CopyOutOfBounds {
                    len,
                    offset,
                    capacity: dst_len,
                })?;
        {
            // SAFETY: the slice is used only with `stream`, which `stream_synced_slice` has
            // made wait on the block's last use; `_src_guard` records the block's event after
            // the copy is queued.
            let (host, _src_guard) = unsafe { src.buffer.stream_synced_slice(stream) };
            let (device, _dst_guard) = view.device_ptr_mut(stream);
            // SAFETY: `host[..len]` is page-locked memory that outlives the copy (the block's
            // `done` event is recorded below and waited on before reuse or free), and `device`
            // addresses `len` bytes of `dst` on this context, ordered on `stream`.
            unsafe { result::memcpy_htod_async(device, &host[..len], stream.cu_stream()) }
                .map_err(driver("cuMemcpyHtoDAsync"))?;
        }
        src.done.record(stream).map_err(driver("cuEventRecord"))?;
        stream.record_event(None).map_err(driver("cuEventRecord"))
    }

    fn download(
        &self,
        _token: CopyToken,
        src: &CudaSlice<u8>,
        span: CopySpan,
        dst: &mut CudaPinned,
    ) -> Result<CudaEvent, GpuError> {
        let CopySpan {
            len,
            device_offset: start,
        } = span;
        check_fits(len, start, src.len())?;
        check_fits(len, 0, dst.buffer.len())?;
        let stream = &self.stream;
        let view = src
            .try_slice(start..start + len)
            .ok_or(GpuError::CopyOutOfBounds {
                len,
                offset: start,
                capacity: src.len(),
            })?;
        {
            let (device, _src_guard) = view.device_ptr(stream);
            // SAFETY: as in `upload`: used only with `stream`, which now waits on the block's
            // last use; the guard records the block's event after the copy.
            let (host, _dst_guard) = unsafe { dst.buffer.stream_synced_mut_slice(stream) };
            // SAFETY: `host[..len]` is page-locked memory that outlives the copy (its `done`
            // event is recorded below and waited on before it is read, reused or freed), and
            // `device` addresses `len` bytes of `src` on this context, ordered on `stream`.
            unsafe { result::memcpy_dtoh_async(&mut host[..len], device, stream.cu_stream()) }
                .map_err(driver("cuMemcpyDtoHAsync"))?;
        }
        dst.done.record(stream).map_err(driver("cuEventRecord"))?;
        stream.record_event(None).map_err(driver("cuEventRecord"))
    }

    fn synchronize(&self, event: &CudaEvent) -> Result<(), GpuError> {
        event.synchronize().map_err(driver("cuEventSynchronize"))
    }

    fn mem_info(&self) -> Result<(u64, u64), GpuError> {
        let (free, total) = self
            .context
            .mem_get_info()
            .map_err(driver("cuMemGetInfo"))?;
        Ok((free as u64, total as u64))
    }
}
