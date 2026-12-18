//! The self-attention launch of [`DecoderStep`]: `wdec_self_attn`. Host reference:
//! [`crate::reference::dec::self_attn`].

use cudakit::cudarc::driver::{CudaStream, CudaView, CudaViewMut, LaunchConfig, PushKernelArg};
use cudakit::{Error, check_len, element_count};

use super::{
    ATTN_THREADS, Cache, DecoderStep, MAX_POSITIONS, StepCall, cache_len, check_layer, check_rows,
};
use crate::kernels::launch::{u32_of, words};

impl DecoderStep {
    /// Causal single-query self-attention of every live stepped row over its positions
    /// `0..=pos[r]` of layer `layer`'s caches, into `out` `[rows][d]` FP16; `qkv` is
    /// `[rows][3d]`. Position `j` of row `r` is read from cache row `hist[r][j]`, so the caches'
    /// rows (`cache.rows`) need not be the stepped rows: an alignment pass's rows read one cache
    /// row per window.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for a buffer that does not match `shape`,
    /// [`Error::DimensionOverflow`] for more than [`MAX_POSITIONS`] positions; a launch error.
    pub(crate) fn self_attn(
        &self,
        stream: &CudaStream,
        call: &StepCall<'_>,
        (qkv, cache): (&CudaView<'_, u16>, &Cache<'_>),
        out: &mut CudaViewMut<'_, u16>,
    ) -> Result<(), Error> {
        let (rows, shape, layer) = (&call.rows, &call.shape, call.layer);
        let (kc, vc, hist) = (cache.kc, cache.vc, cache.hist);
        check_rows(rows, shape)?;
        if shape.positions > MAX_POSITIONS {
            return Err(Error::DimensionOverflow {
                context: "wdec_self_attn positions (at most 448)",
                value: shape.positions,
            });
        }
        check_len(
            "wdec_self_attn qkv",
            element_count("wdec_self_attn", &[shape.rows, 3 * shape.d])?,
            qkv.len(),
        )?;
        check_len("wdec_self_attn kc", cache_len(shape, cache.rows)?, kc.len())?;
        check_len("wdec_self_attn vc", cache_len(shape, cache.rows)?, vc.len())?;
        check_len("wdec_self_attn hist", rows.tok.len(), hist.len())?;
        check_len(
            "wdec_self_attn out",
            element_count("wdec_self_attn", &[shape.rows, shape.d])?,
            out.len(),
        )?;
        check_layer(layer, shape)?;
        let lens = [
            qkv.len() as u64,
            rows.pos.len() as u64,
            rows.flags.len() as u64,
            words("wdec_self_attn kc", kc.len())?,
            vc.len() as u64,
            out.len() as u64,
        ];
        let dims = [
            u32_of("d", shape.d)?,
            u32_of("positions", shape.positions)?,
            u32_of("cache rows", cache.rows)?,
            u32_of("layer", layer)?,
        ];
        let grid = LaunchConfig {
            grid_dim: (
                u32_of("wdec rows", shape.rows)?,
                u32_of("heads", shape.heads())?,
                1,
            ),
            block_dim: (ATTN_THREADS, 1, 1),
            shared_mem_bytes: 0,
        };
        if shape.rows == 0 {
            return Ok(());
        }
        let hist_len = hist.len() as u64;
        let mut launch = stream.launch_builder(&self.self_attn);
        launch
            .arg(qkv)
            .arg(&lens[0])
            .arg(rows.pos)
            .arg(&lens[1])
            .arg(rows.flags)
            .arg(&lens[2])
            .arg(hist)
            .arg(&hist_len)
            .arg(kc)
            .arg(&lens[3])
            .arg(vc)
            .arg(&lens[4])
            .arg(out)
            .arg(&lens[5]);
        for dim in &dims {
            launch.arg(dim);
        }
        // SAFETY: `wdec_self_attn(qkv: &[u16], pos: &[i32], flags: &[u32], hist: &[i32], kc:
        // &[u32], vc: &[u16], out: DisjointSlice<u16>, d, positions, lane_rows, layer: u32)`,
        // each slice as pointer and u64 length (`kc` in words), with `lane_rows` the caches'
        // rows per layer; lengths checked against the shape and those rows, a history entry
        // outside the caches' rows is read as NaN by the kernel,
        // `positions <= 448` (the kernel's static score buffer), grid (rows, heads) of 128
        // threads, and a block writes only its row's head.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }
}
