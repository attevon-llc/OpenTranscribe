//! Launchers of the `wattn` area: the fused encoder self-attention (WN plan section 2.4, row 10).
//! Host reference: [`crate::reference::attn`].

use cudakit::cudarc::driver::sys::CUfunction_attribute;
use cudakit::cudarc::driver::{
    CudaFunction, CudaStream, CudaView, CudaViewMut, LaunchConfig, PushKernelArg,
};
use cudakit::{Error, check_len, element_count};

use super::launch::u32_of;
use super::{WhisperArea, WhisperKernels};
use crate::reference::attn::EncAttention;

/// The `wattn` entry points the host looks up.
pub const ENTRIES: &[&str] = &[ENC_FLASH];

const ENC_FLASH: &str = "wattn_enc_flash_f16";

/// Head width the kernel is unrolled for; the kernel's `HEAD_DIM`.
pub const HEAD_DIM: usize = 64;

/// Most warps per block the launcher accepts (128 query rows per block).
pub const MAX_WARPS: usize = 8;

/// Dynamic shared memory of a block of `warps` warps: the kernel's `shared_bytes`, `16 · warps`
/// query rows and two double-buffered 64-key tiles of K and V, rows of 72 halves.
#[must_use]
pub const fn shared_bytes(warps: usize) -> usize {
    (16 * warps + 4 * 64) * (HEAD_DIM + 8) * 2
}

/// The largest dynamic shared memory a block gets without opting in.
const DEFAULT_SHARED_LIMIT: usize = 48 * 1024;

/// The fused encoder self-attention, `softmax(q kᵀ / 8) v` per head, over the fused QKV
/// projection. sm_80 and newer: on an older device [`Self::load`] fails with cudakit's typed
/// error, which selects the unfused path (LN-K).
#[derive(Debug)]
pub struct EncoderAttention {
    function: CudaFunction,
    warps: usize,
}

impl EncoderAttention {
    /// Loads the `wattn` area for blocks of `warps` warps (1 to [`MAX_WARPS`]; mimizuku uses
    /// 4), opting the kernel in to more than 48 KiB of shared memory when `warps` needs it,
    /// through any runtime that carries the area ([`WhisperArea`]).
    ///
    /// # Errors
    ///
    /// [`Error::DimensionOverflow`] for a warp count out of range; cudakit's error when the area
    /// is not compiled in or the device is older than sm_80; the driver's when the opt-in fails.
    pub fn load<K: WhisperArea>(
        runtime: &cudakit::Runtime<K>,
        warps: usize,
    ) -> Result<Self, Error> {
        if !(1..=MAX_WARPS).contains(&warps) {
            return Err(Error::DimensionOverflow {
                context: "wattn warps per block (1 to 8)",
                value: warps,
            });
        }
        let kernels = runtime.load_embedded(K::whisper(WhisperKernels::Attn))?;
        let function = kernels.function(ENC_FLASH)?;
        let bytes = shared_bytes(warps);
        if bytes > DEFAULT_SHARED_LIMIT {
            let bytes = i32::try_from(bytes).map_err(|_| Error::DimensionOverflow {
                context: "wattn shared bytes",
                value: bytes,
            })?;
            function.set_attribute(
                CUfunction_attribute::CU_FUNC_ATTRIBUTE_MAX_DYNAMIC_SHARED_SIZE_BYTES,
                bytes,
            )?;
        }
        Ok(Self { function, warps })
    }

    /// Queues the attention of `qkv` (`[batch · frames, 3d]` FP16) into `out`
    /// (`[batch · frames, d]` FP16) on `stream`.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] when `d` is not a multiple of 64 or a buffer does not match the
    /// shape; a launch error.
    pub fn launch(
        &self,
        stream: &CudaStream,
        qkv: &CudaView<'_, u16>,
        out: &mut CudaViewMut<'_, u16>,
        shape: EncAttention,
    ) -> Result<(), Error> {
        let EncAttention { batch, frames, d } = shape;
        if d == 0 || !d.is_multiple_of(HEAD_DIM) {
            return Err(Error::BufferLength {
                context: "wattn width, a multiple of 64",
                expected: d.div_ceil(HEAD_DIM).max(1) * HEAD_DIM,
                actual: d,
            });
        }
        check_len(
            "wattn qkv",
            element_count("wattn", &[batch, frames, 3 * d])?,
            qkv.len(),
        )?;
        check_len(
            "wattn out",
            element_count("wattn", &[batch, frames, d])?,
            out.len(),
        )?;
        let (qkv_len, out_len) = (qkv.len() as u64, out.len() as u64);
        let (d32, frames32) = (u32_of("d", d)?, u32_of("frames", frames)?);
        let rows = 16 * self.warps;
        let grid = LaunchConfig {
            grid_dim: (
                u32_of("query tiles", frames.div_ceil(rows))?.max(1),
                u32_of("heads", d / HEAD_DIM)?,
                u32_of("windows", batch)?.max(1),
            ),
            block_dim: (u32_of("threads", 32 * self.warps)?, 1, 1),
            shared_mem_bytes: u32_of("shared bytes", shared_bytes(self.warps))?,
        };
        if batch == 0 || frames == 0 {
            return Ok(());
        }
        let mut launch = stream.launch_builder(&self.function);
        launch
            .arg(qkv)
            .arg(&qkv_len)
            .arg(out)
            .arg(&out_len)
            .arg(&d32)
            .arg(&frames32);
        // SAFETY: `wattn_enc_flash_f16(qkv: &[u16], out: DisjointSlice<u16>, d: u32,
        // frames: u32)`, each slice as pointer and u64 length; both match the shape, `d` is a
        // multiple of 64 so every staged row is 16-byte aligned, the grid is (query tiles,
        // heads, windows) with `32 · warps` threads, and the block gets `shared_bytes(warps)`
        // of dynamic shared memory, opted in at load above 48 KiB.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::shared_bytes;

    #[test]
    fn four_warps_take_mimizukus_static_shared_memory() {
        // Plan F4: five 64 x 72-half tiles, 46,080 bytes, under the 48 KiB default.
        assert_eq!(shared_bytes(4), 46_080);
        assert!(shared_bytes(8) > 48 * 1024);
    }
}
