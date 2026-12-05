//! Launchers of the `wdec` area: the decoder step kernels (WN plan section 2.4, rows 11-18).
//! Host references: [`crate::reference::dec`]; the whole step they make:
//! [`crate::reference::dec_step`].
//!
//! The kernels work on the lane device state of plan section 5.0 ([`crate::lane::state`]): the
//! caller passes views of the lane's buffers, and every value that changes between steps is read
//! from them, so a captured step graph replays unchanged (WN-3). The step order is in the kernel
//! source's docs (`engine/kernels/ot-whisper-kernels/src/wdec.rs`): [`DecoderStep::embed`], then
//! per layer [`DecoderStep::kv_write`], [`DecoderStep::self_attn`], [`DecoderStep::cross_attn`]
//! around the GEMMs and layer norms, and after the search kernels [`DecoderStep::advance`].

mod cross;

use cudakit::cudarc::driver::{
    CudaFunction, CudaStream, CudaView, CudaViewMut, LaunchConfig, PushKernelArg,
};
use cudakit::{Error, check_len, element_count};

pub use self::cross::{Capture, Cross, CrossScratch, MAX_WIDTH};
use super::launch::{elements, u32_of, words};
use super::{WhisperKernels, WhisperRuntime};
pub use crate::reference::dec::StepShape;

/// The `wdec` entry points the host looks up.
pub const ENTRIES: &[&str] = &[
    EMBED,
    KV_WRITE,
    SELF_ATTN,
    cross::SCORES,
    cross::PV,
    cross::COMBINE,
    ADVANCE,
];

const EMBED: &str = "wdec_embed";
const KV_WRITE: &str = "wdec_kv_write";
const SELF_ATTN: &str = "wdec_self_attn";
const ADVANCE: &str = "wdec_advance";

/// Head width of every Whisper model, the kernels' `HEAD_DIM`.
pub const HEAD_DIM: usize = 64;

/// Most positions `wdec_self_attn` holds scores for (`MAX_POSITIONS` in the kernel source).
pub const MAX_POSITIONS: usize = 448;

/// Threads per block of the attention kernels (`ATTN_THREADS` in the kernel source).
const ATTN_THREADS: u32 = 128;

/// Threads per block of the row-copy kernels (embedding, KV write).
const ROW_THREADS: u32 = 128;

/// The per-row state every step kernel reads: `tok` `[lane_rows][positions]`, `pos` and
/// `flags` `[lane_rows]`.
#[derive(Debug, Clone, Copy)]
pub struct Rows<'a> {
    /// Tokens.
    pub tok: &'a CudaView<'a, i32>,
    /// Positions.
    pub pos: &'a CudaView<'a, i32>,
    /// Flags (`crate::lane::state::flag`).
    pub flags: &'a CudaView<'a, u32>,
}

/// One kernel call's context: the row state, the shape and the decoder layer (ignored by
/// [`DecoderStep::embed`]).
#[derive(Debug, Clone, Copy)]
pub struct StepCall<'a> {
    /// The row state.
    pub rows: Rows<'a>,
    /// The geometry.
    pub shape: StepShape,
    /// The decoder layer.
    pub layer: usize,
}

/// The lane's self-attention caches `kc`, `vc` `[layers][lane_rows][positions][d]` FP16 and its
/// history table, for writing.
#[derive(Debug)]
pub struct CacheMut<'a, 'b> {
    /// Keys.
    pub kc: &'b mut CudaViewMut<'a, u16>,
    /// Values.
    pub vc: &'b mut CudaViewMut<'a, u16>,
    /// The history table `hist` `[lane_rows][positions]`.
    pub hist: &'b mut CudaViewMut<'a, i32>,
}

/// The lane's self-attention caches and history table, for reading.
#[derive(Debug, Clone, Copy)]
pub struct Cache<'a> {
    /// Keys.
    pub kc: &'a CudaView<'a, u16>,
    /// Values.
    pub vc: &'a CudaView<'a, u16>,
    /// The history table `hist` `[lane_rows][positions]` (WN-6).
    pub hist: &'a CudaView<'a, i32>,
}

/// What [`DecoderStep::advance`] moves: the lane's `pos` `[lane_rows]` and its step counter
/// `step` `[1]`.
#[derive(Debug)]
pub struct Counters<'a, 'b> {
    /// Positions.
    pub pos: &'b mut CudaViewMut<'a, i32>,
    /// The step counter.
    pub step: &'b mut CudaViewMut<'a, u32>,
}

/// The decoder's learned embeddings, FP16.
#[derive(Debug, Clone, Copy)]
pub struct Embedding<'a> {
    /// Token embedding `[vocab][d]` (tied with the output projection).
    pub tokens: &'a CudaView<'a, u16>,
    /// Positions `[positions][d]`.
    pub positions: &'a CudaView<'a, u16>,
}

/// The step kernels of the `wdec` area. Every method queues its launches on `stream` after
/// checking each buffer against the shape, because the kernels index unchecked.
#[derive(Debug)]
pub struct DecoderStep {
    embed: CudaFunction,
    kv_write: CudaFunction,
    self_attn: CudaFunction,
    scores: CudaFunction,
    pv: CudaFunction,
    combine: CudaFunction,
    advance: CudaFunction,
}

/// Checks the shape every step kernel relies on and the row state's lengths.
fn check_rows(rows: &Rows<'_>, shape: &StepShape) -> Result<(), Error> {
    if shape.d == 0 || !shape.d.is_multiple_of(HEAD_DIM) {
        return Err(Error::BufferLength {
            context: "wdec width, a multiple of 64",
            expected: shape.d.div_ceil(HEAD_DIM).max(1) * HEAD_DIM,
            actual: shape.d,
        });
    }
    if shape.width == 0 || shape.rows > shape.lane_rows || !shape.rows.is_multiple_of(shape.width) {
        return Err(Error::DimensionOverflow {
            context: "wdec rows: whole groups of `width`, at most the lane's",
            value: shape.rows,
        });
    }
    check_len(
        "wdec tok",
        element_count("wdec tok", &[shape.lane_rows, shape.positions])?,
        rows.tok.len(),
    )?;
    check_len("wdec pos", shape.lane_rows, rows.pos.len())?;
    check_len("wdec flags", shape.lane_rows, rows.flags.len())
}

/// The length of the lane cache `[layers][lane_rows][positions][d]`.
fn cache_len(shape: &StepShape) -> Result<usize, Error> {
    element_count(
        "wdec cache",
        &[shape.layers, shape.lane_rows, shape.positions, shape.d],
    )
}

/// A grid of one block per stepped row.
fn per_row(shape: &StepShape, threads: u32) -> Result<LaunchConfig, Error> {
    Ok(LaunchConfig {
        grid_dim: (u32_of("wdec rows", shape.rows)?, 1, 1),
        block_dim: (threads, 1, 1),
        shared_mem_bytes: 0,
    })
}

impl DecoderStep {
    /// Loads the `wdec` area.
    ///
    /// # Errors
    ///
    /// cudakit's error when the area is not compiled in or not built for this device.
    pub fn load(runtime: &WhisperRuntime) -> Result<Self, Error> {
        let kernels = runtime.load_embedded(WhisperKernels::Dec)?;
        Ok(Self {
            embed: kernels.function(EMBED)?,
            kv_write: kernels.function(KV_WRITE)?,
            self_attn: kernels.function(SELF_ATTN)?,
            scores: kernels.function(cross::SCORES)?,
            pv: kernels.function(cross::PV)?,
            combine: kernels.function(cross::COMBINE)?,
            advance: kernels.function(ADVANCE)?,
        })
    }

    /// `x[r] = round(tok_emb[tok[r][pos[r]]] + pos_emb[pos[r]])` for every live stepped row,
    /// zero for the others; `x` is `[rows][d]` FP16.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for a buffer that does not match `shape`; a launch error.
    pub fn embed(
        &self,
        stream: &CudaStream,
        call: &StepCall<'_>,
        table: &Embedding<'_>,
        x: &mut CudaViewMut<'_, u16>,
    ) -> Result<(), Error> {
        let (rows, shape) = (&call.rows, &call.shape);
        check_rows(rows, shape)?;
        let d = shape.d;
        check_len(
            "wdec_embed positions",
            element_count("wdec_embed", &[shape.positions, d])?,
            table.positions.len(),
        )?;
        if !table.tokens.len().is_multiple_of(d) {
            return Err(Error::BufferLength {
                context: "wdec_embed token table, whole rows of d",
                expected: table.tokens.len() / d * d,
                actual: table.tokens.len(),
            });
        }
        check_len(
            "wdec_embed x",
            element_count("wdec_embed", &[shape.rows, d])?,
            x.len(),
        )?;
        let vocab = u32_of("vocab", table.tokens.len() / d)?;
        let lens = [
            rows.tok.len() as u64,
            rows.pos.len() as u64,
            rows.flags.len() as u64,
            words("wdec_embed tokens", table.tokens.len())?,
            words("wdec_embed positions", table.positions.len())?,
            words("wdec_embed x", x.len())?,
        ];
        let (d32, t32) = (u32_of("d", d)?, u32_of("positions", shape.positions)?);
        if shape.rows == 0 {
            return Ok(());
        }
        let mut launch = stream.launch_builder(&self.embed);
        launch
            .arg(rows.tok)
            .arg(&lens[0])
            .arg(rows.pos)
            .arg(&lens[1])
            .arg(rows.flags)
            .arg(&lens[2])
            .arg(table.tokens)
            .arg(&lens[3])
            .arg(table.positions)
            .arg(&lens[4])
            .arg(x)
            .arg(&lens[5])
            .arg(&d32)
            .arg(&t32)
            .arg(&vocab);
        // SAFETY: `wdec_embed(tok: &[i32], pos: &[i32], flags: &[u32], emb: &[u32], pos_emb:
        // &[u32], x: DisjointSlice<u32>, d: u32, positions: u32, vocab: u32)`, each slice as
        // pointer and u64 length (FP16 tables and `x` in words, `d` even); every length was
        // checked against the shape; one block per stepped row.
        unsafe { launch.launch(per_row(shape, ROW_THREADS)?) }?;
        Ok(())
    }

    /// The layer's K and V of every live stepped row (columns `[d, 3d)` of `qkv` `[rows][3d]`)
    /// into slot `(layer, r, pos[r])` of the lane caches `kc`, `vc`.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for a buffer that does not match `shape`; a launch error.
    pub fn kv_write(
        &self,
        stream: &CudaStream,
        call: &StepCall<'_>,
        qkv: &CudaView<'_, u16>,
        cache: &mut CacheMut<'_, '_>,
    ) -> Result<(), Error> {
        let (rows, shape, layer) = (&call.rows, &call.shape, call.layer);
        let CacheMut { kc, vc, hist } = cache;
        check_rows(rows, shape)?;
        check_len(
            "wdec_kv_write qkv",
            element_count("wdec_kv_write", &[shape.rows, 3 * shape.d])?,
            qkv.len(),
        )?;
        check_len("wdec_kv_write kc", cache_len(shape)?, kc.len())?;
        check_len("wdec_kv_write vc", cache_len(shape)?, vc.len())?;
        check_len("wdec_kv_write hist", rows.tok.len(), hist.len())?;
        check_layer(layer, shape)?;
        let lens = [
            words("wdec_kv_write qkv", qkv.len())?,
            rows.pos.len() as u64,
            rows.flags.len() as u64,
            words("wdec_kv_write kc", kc.len())?,
            words("wdec_kv_write vc", vc.len())?,
            hist.len() as u64,
        ];
        let dims = [
            u32_of("d", shape.d)?,
            u32_of("positions", shape.positions)?,
            u32_of("lane rows", shape.lane_rows)?,
            u32_of("layer", layer)?,
        ];
        if shape.rows == 0 {
            return Ok(());
        }
        let mut launch = stream.launch_builder(&self.kv_write);
        launch
            .arg(qkv)
            .arg(&lens[0])
            .arg(rows.pos)
            .arg(&lens[1])
            .arg(rows.flags)
            .arg(&lens[2])
            .arg(&mut **kc)
            .arg(&lens[3])
            .arg(&mut **vc)
            .arg(&lens[4])
            .arg(&mut **hist)
            .arg(&lens[5]);
        for dim in &dims {
            launch.arg(dim);
        }
        // SAFETY: `wdec_kv_write(qkv: &[u32], pos: &[i32], flags: &[u32], kc:
        // DisjointSlice<u32>, vc: DisjointSlice<u32>, hist: DisjointSlice<i32>, d, positions,
        // lane_rows, layer: u32)`, each slice as pointer and u64 length (FP16 in words); the
        // caches hold every slot of the shape, `hist` every `(row, position)`, and
        // `layer < layers`; one block per stepped row, and a row writes only its own slot.
        unsafe { launch.launch(per_row(shape, ROW_THREADS)?) }?;
        Ok(())
    }

    /// Causal single-query self-attention of every live stepped row over its positions
    /// `0..=pos[r]` of layer `layer`'s caches, into `out` `[rows][d]` FP16; `qkv` is
    /// `[rows][3d]`.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for a buffer that does not match `shape`,
    /// [`Error::DimensionOverflow`] for more than [`MAX_POSITIONS`] positions; a launch error.
    pub fn self_attn(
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
        check_len("wdec_self_attn kc", cache_len(shape)?, kc.len())?;
        check_len("wdec_self_attn vc", cache_len(shape)?, vc.len())?;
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
            u32_of("lane rows", shape.lane_rows)?,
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
        // each slice as pointer and u64 length (`kc` in words); lengths checked against the
        // shape, a history entry outside the lane is read as NaN by the kernel,
        // `positions <= 448` (the kernel's static score buffer), grid (rows, heads) of 128
        // threads, and a block writes only its row's head.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }

    /// `pos[r] += 1` for every live stepped row, after the search kernels, and one more on the
    /// lane's step counter `step` (`[1]`).
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for a buffer that does not match `shape`; a launch error.
    pub fn advance(
        &self,
        stream: &CudaStream,
        counters: &mut Counters<'_, '_>,
        flags: &CudaView<'_, u32>,
        shape: &StepShape,
    ) -> Result<(), Error> {
        let Counters { pos, step } = counters;
        check_len("wdec_advance pos", shape.lane_rows, pos.len())?;
        check_len("wdec_advance flags", shape.lane_rows, flags.len())?;
        check_len("wdec_advance step", 1, step.len())?;
        if shape.rows > shape.lane_rows {
            return Err(Error::DimensionOverflow {
                context: "wdec_advance rows (at most the lane's)",
                value: shape.rows,
            });
        }
        // The kernel advances `pos.len()` rows: pass the stepped rows only.
        let (rows, flags_len, one) = (shape.rows as u64, flags.len() as u64, 1u64);
        let positions = u32_of("positions", shape.positions)?;
        let mut launch = stream.launch_builder(&self.advance);
        launch
            .arg(&mut **pos)
            .arg(&rows)
            .arg(flags)
            .arg(&flags_len)
            .arg(&mut **step)
            .arg(&one)
            .arg(&positions);
        // SAFETY: `wdec_advance(pos: DisjointSlice<i32>, flags: &[u32], step:
        // DisjointSlice<u32>, positions: u32)`, each slice as pointer and u64 length; `pos` is
        // passed with the stepped row count, at most its length; `step` holds one counter; the
        // grid covers every stepped row (and at least one thread for the counter).
        unsafe { launch.launch(elements("wdec_advance", shape.rows)?) }?;
        Ok(())
    }
}

/// `layer` is one of the cache's layers.
fn check_layer(layer: usize, shape: &StepShape) -> Result<(), Error> {
    if layer >= shape.layers {
        return Err(Error::DimensionOverflow {
            context: "wdec layer (below the decoder's layer count)",
            value: layer,
        });
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::ENTRIES;
    use crate::lane::state::flag;

    /// The kernel crate cannot depend on this one, so its copies of the flag bits are read from
    /// its source.
    #[test]
    fn the_kernels_flag_bits_are_the_lanes() {
        let source = include_str!("../../../../kernels/ot-whisper-kernels/src/wdec.rs");
        for (name, bits) in [
            ("ACTIVE", flag::ACTIVE),
            ("DONE", flag::DONE),
            ("CAPTURE", flag::CAPTURE),
        ] {
            let line = format!("pub const {name}: u32 = {bits:#x};");
            assert!(source.contains(&line), "the kernel source lacks `{line}`");
        }
    }

    #[test]
    fn every_entry_carries_the_area_prefix() {
        assert!(ENTRIES.iter().all(|e| e.starts_with("wdec_")));
    }
}
