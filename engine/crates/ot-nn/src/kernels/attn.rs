//! Launchers of the `nattn` area's flash entries: length-masked fused attention at head widths
//! 64 and 32, and at width 64 with MPNet's relative position bias. Host references:
//! [`crate::reference::attn`], [`crate::reference::relbias`]. The area's DeBERTa entry is
//! [`super::deberta`]'s.

use cudakit::cudarc::driver::sys::CUfunction_attribute;
use cudakit::cudarc::driver::{
    CudaFunction, CudaStream, CudaView, CudaViewMut, LaunchConfig, PushKernelArg,
};
use cudakit::{Error, check_len, element_count};
use ot_whisper::kernels::launch::u32_of;

use super::{NnKernels, NnRuntime};
use crate::reference::attn::LenAttention;
use crate::reference::relbias::BUCKETS;

/// The `nattn` entry points the host looks up.
pub(crate) const ENTRIES: &[&str] = &[FLASH_H64, FLASH_H32, RELBIAS_H64, super::deberta::REL];

const FLASH_H64: &str = "nattn_flash_lens_h64";
const FLASH_H32: &str = "nattn_flash_lens_h32";
const RELBIAS_H64: &str = "nattn_flash_relbias_h64";

/// Most warps per block the launcher accepts (128 query rows per block).
pub(crate) const MAX_WARPS: usize = 8;

/// Keys per tile; the kernel's `KEY_TILE`.
const KEY_TILE: usize = 64;

/// Dynamic shared memory of a block of `warps` warps at head width `head_dim`: the kernel's
/// `shared_bytes`, `16 · warps` query rows and two double-buffered 64-key tiles of K and V,
/// rows of `head_dim + 8` halves.
#[must_use]
pub(crate) const fn shared_bytes(warps: usize, head_dim: usize) -> usize {
    (16 * warps + 4 * KEY_TILE) * (head_dim + 8) * 2
}

/// The largest dynamic shared memory a block gets without opting in.
const DEFAULT_SHARED_LIMIT: usize = 48 * 1024;

/// The flash entries of the `nattn` area, loaded for one warp count. sm_80 and newer: on an
/// older device [`Self::load`] fails with cudakit's typed error.
#[derive(Debug)]
pub struct LenFlashAttention {
    h64: CudaFunction,
    h32: CudaFunction,
    relbias: CudaFunction,
    warps: usize,
}

/// Opts `function` in to `shared_bytes(warps, head_dim)` when that is above the default.
fn opt_in(function: &CudaFunction, warps: usize, head_dim: usize) -> Result<(), Error> {
    let bytes = shared_bytes(warps, head_dim);
    if bytes > DEFAULT_SHARED_LIMIT {
        let bytes = i32::try_from(bytes).map_err(|_| Error::DimensionOverflow {
            context: "nattn shared bytes",
            value: bytes,
        })?;
        function.set_attribute(
            CUfunction_attribute::CU_FUNC_ATTRIBUTE_MAX_DYNAMIC_SHARED_SIZE_BYTES,
            bytes,
        )?;
    }
    Ok(())
}

impl LenFlashAttention {
    /// Loads the `nattn` area for blocks of `warps` warps (1 to `MAX_WARPS`).
    ///
    /// # Errors
    ///
    /// [`Error::DimensionOverflow`] for a warp count out of range; cudakit's error when the area
    /// is not compiled in or the device is older than sm_80; the driver's when the opt-in fails.
    pub fn load(runtime: &NnRuntime, warps: usize) -> Result<Self, Error> {
        if !(1..=MAX_WARPS).contains(&warps) {
            return Err(Error::DimensionOverflow {
                context: "nattn warps per block (1 to 8)",
                value: warps,
            });
        }
        let kernels = runtime.load_embedded(NnKernels::Attn)?;
        let (h64, h32) = (kernels.function(FLASH_H64)?, kernels.function(FLASH_H32)?);
        let relbias = kernels.function(RELBIAS_H64)?;
        opt_in(&h64, warps, 64)?;
        opt_in(&h32, warps, 32)?;
        opt_in(&relbias, warps, 64)?;
        Ok(Self {
            h64,
            h32,
            relbias,
            warps,
        })
    }

    /// Queues MPNet's attention of `qkv` (`[batch · seq, 3d]` FP16, heads of 64) into `out`
    /// (`[batch · seq, d]` FP16): [`Self::launch`] with `bias[head][bucket]` (FP32
    /// `[d / 64][32]`, the transposed `relative_attention_bias` weight) added to each scaled
    /// score.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for a head width other than 64, a `d` that is not a multiple of
    /// it, or a buffer that does not match the shape; a launch error.
    pub fn launch_relbias(
        &self,
        stream: &CudaStream,
        (qkv, lens, bias): (&CudaView<'_, u16>, &CudaView<'_, u32>, &CudaView<'_, f32>),
        out: &mut CudaViewMut<'_, u16>,
        shape: LenAttention,
    ) -> Result<(), Error> {
        if shape.head_dim != 64 {
            return Err(Error::BufferLength {
                context: "nattn relative-bias head width, 64",
                expected: 64,
                actual: shape.head_dim,
            });
        }
        let Some(grid) = self.grid((qkv, lens), out, shape)? else {
            return Ok(());
        };
        check_len(
            "nattn relative-bias table, heads x 32",
            element_count("nattn bias", &[shape.d / 64, BUCKETS])?,
            bias.len(),
        )?;
        let (qkv_len, lens_len, bias_len, out_len) = (
            qkv.len() as u64,
            lens.len() as u64,
            bias.len() as u64,
            out.len() as u64,
        );
        let (d32, seq32) = (u32_of("d", shape.d)?, u32_of("seq", shape.seq)?);
        let mut launch = stream.launch_builder(&self.relbias);
        launch
            .arg(qkv)
            .arg(&qkv_len)
            .arg(lens)
            .arg(&lens_len)
            .arg(bias)
            .arg(&bias_len)
            .arg(out)
            .arg(&out_len)
            .arg(&d32)
            .arg(&seq32)
            .arg(&shape.scale);
        // SAFETY: `nattn_flash_relbias_h64(qkv: &[u16], lens: &[u32], bias: &[f32], out:
        // DisjointSlice<u16>, d: u32, seq: u32, scale: f32)`, each slice as pointer and u64
        // length; `grid` checked qkv, lens and out against the shape and the head width, the
        // table holds `heads · 32` values (buckets are below 32), and the block gets
        // `shared_bytes(warps, 64)` of dynamic shared memory, opted in at load.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }

    /// The checked launch configuration of `shape`, or `None` when it is empty.
    fn grid(
        &self,
        (qkv, lens): (&CudaView<'_, u16>, &CudaView<'_, u32>),
        out: &CudaViewMut<'_, u16>,
        shape: LenAttention,
    ) -> Result<Option<LaunchConfig>, Error> {
        let LenAttention {
            batch,
            seq,
            d,
            head_dim,
            ..
        } = shape;
        if d == 0 || !d.is_multiple_of(head_dim) {
            return Err(Error::BufferLength {
                context: "nattn width, a multiple of the head width",
                expected: d.div_ceil(head_dim).max(1) * head_dim,
                actual: d,
            });
        }
        check_len(
            "nattn qkv",
            element_count("nattn", &[batch, seq, 3 * d])?,
            qkv.len(),
        )?;
        check_len("nattn lens", batch, lens.len())?;
        check_len(
            "nattn out",
            element_count("nattn", &[batch, seq, d])?,
            out.len(),
        )?;
        if batch == 0 || seq == 0 {
            return Ok(None);
        }
        let rows = 16 * self.warps;
        Ok(Some(LaunchConfig {
            grid_dim: (
                u32_of("query tiles", seq.div_ceil(rows))?,
                u32_of("heads", d / head_dim)?,
                u32_of("items", batch)?,
            ),
            block_dim: (u32_of("threads", 32 * self.warps)?, 1, 1),
            shared_mem_bytes: u32_of("shared bytes", shared_bytes(self.warps, head_dim))?,
        }))
    }

    /// Queues the attention of `qkv` (`[batch · seq, 3d]` FP16) into `out` (`[batch · seq, d]`
    /// FP16), item `g` attending to its first `lens[g]` keys, on `stream`.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for a head width other than 64 or 32, a `d` that is not a
    /// multiple of it, or a buffer that does not match the shape; a launch error.
    pub fn launch(
        &self,
        stream: &CudaStream,
        (qkv, lens): (&CudaView<'_, u16>, &CudaView<'_, u32>),
        out: &mut CudaViewMut<'_, u16>,
        shape: LenAttention,
    ) -> Result<(), Error> {
        let LenAttention {
            seq,
            d,
            head_dim,
            scale,
            ..
        } = shape;
        let function = match head_dim {
            64 => &self.h64,
            32 => &self.h32,
            _ => {
                return Err(Error::BufferLength {
                    context: "nattn head width, 64 or 32",
                    expected: 64,
                    actual: head_dim,
                });
            }
        };
        let Some(grid) = self.grid((qkv, lens), out, shape)? else {
            return Ok(());
        };
        let (qkv_len, lens_len, out_len) = (qkv.len() as u64, lens.len() as u64, out.len() as u64);
        let (d32, seq32) = (u32_of("d", d)?, u32_of("seq", seq)?);
        let mut launch = stream.launch_builder(function);
        launch
            .arg(qkv)
            .arg(&qkv_len)
            .arg(lens)
            .arg(&lens_len)
            .arg(out)
            .arg(&out_len)
            .arg(&d32)
            .arg(&seq32)
            .arg(&scale);
        // SAFETY: `nattn_flash_lens_h{64,32}(qkv: &[u16], lens: &[u32], out: DisjointSlice<u16>,
        // d: u32, seq: u32, scale: f32)`, each slice as pointer and u64 length; all three match
        // the shape, `d` is a multiple of the entry's head width so every staged row is 16-byte
        // aligned, the kernel clamps each length to `seq`, the grid is (query tiles, heads,
        // items) with `32 · warps` threads, and the block gets `shared_bytes(warps, head_dim)`
        // of dynamic shared memory, opted in at load above 48 KiB.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::shared_bytes;

    #[test]
    fn shared_memory_matches_the_whisper_kernel_at_width_64() {
        // Same tiles as `wattn_enc_flash_f16` (ot_whisper::kernels::attn::shared_bytes).
        for warps in 1..=8 {
            assert_eq!(
                shared_bytes(warps, 64),
                ot_whisper::kernels::attn::shared_bytes(warps)
            );
        }
        // Width 32: rows of 40 halves.
        assert_eq!(shared_bytes(4, 32), (64 + 256) * 40 * 2);
        assert!(shared_bytes(4, 32) <= 48 * 1024);
    }
}
