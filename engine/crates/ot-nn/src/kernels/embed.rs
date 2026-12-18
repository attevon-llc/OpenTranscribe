//! Launcher of the `nembed` area: the embedding gather fused with the layer norm.
//! Host reference: [`crate::reference::embed`].

use cudakit::cudarc::driver::{
    CudaFunction, CudaStream, CudaView, CudaViewMut, LaunchConfig, PushKernelArg,
};
use cudakit::{Error, check_len, element_count};
use ot_whisper::kernels::launch::{u32_of, words};

use super::{Act, NnKernels, NnRuntime};
use crate::reference::embed::EmbedShape;

/// The `nembed` entry points the host looks up.
pub(crate) const ENTRIES: &[&str] = &[EMBED_LN, EMBED_LN_F32];

const EMBED_LN: &str = "nembed_ln";
const EMBED_LN_F32: &str = "nembed_ln_f32";

/// Widest row the kernel takes; the kernel's `MAX_D`.
pub const MAX_D: usize = 1024;

/// Threads per block, one block per token row.
pub(crate) const ROW_THREADS: u32 = 128;

/// The device tables of one model's embedding block: FP16 bits, or FP32 in the FP32 mode.
#[derive(Debug, Clone, Copy)]
pub struct EmbedTables<'a, T = u16> {
    /// Word table `[vocab, d]`.
    pub word: &'a CudaView<'a, T>,
    /// Position table `[positions, d]`, if the model adds positions to its input.
    pub pos: Option<&'a CudaView<'a, T>>,
    /// Token type table `[types, d]`, if the model has token types.
    pub types: Option<&'a CudaView<'a, T>>,
    /// Layer norm weight `[d]`.
    pub w: &'a CudaView<'a, T>,
    /// Layer norm bias `[d]`.
    pub b: &'a CudaView<'a, T>,
}

/// The per-call device inputs.
#[derive(Debug, Clone, Copy)]
pub struct EmbedIds<'a> {
    /// Token ids `[batch · seq]`.
    pub ids: &'a CudaView<'a, i32>,
    /// Valid tokens per item `[batch]`.
    pub lens: &'a CudaView<'a, u32>,
    /// Token type ids `[batch · seq]`; `None` is type 0 everywhere.
    pub type_ids: Option<&'a CudaView<'a, i32>>,
}

/// `nembed_ln` and `nembed_ln_f32`, loaded.
#[derive(Debug)]
pub struct EmbedNorm {
    function: CudaFunction,
    function_f32: CudaFunction,
}

/// `table`'s rows of `d`, checking it holds whole rows.
fn table_rows(context: &'static str, len: usize, d: usize) -> Result<usize, Error> {
    if !len.is_multiple_of(d) {
        return Err(Error::BufferLength {
            context,
            expected: len.div_ceil(d) * d,
            actual: len,
        });
    }
    Ok(len / d)
}

impl EmbedNorm {
    /// Loads the `nembed` area.
    ///
    /// # Errors
    ///
    /// cudakit's error when the area is not compiled in or not built for this device.
    pub fn load(runtime: &NnRuntime) -> Result<Self, Error> {
        let kernels = runtime.load_embedded(NnKernels::Embed)?;
        Ok(Self {
            function: kernels.function(EMBED_LN)?,
            function_f32: kernels.function(EMBED_LN_F32)?,
        })
    }

    /// Queues the embedding rows of `inputs` into `out` (`[batch · seq, d]`) on `stream`: FP16
    /// (`nembed_ln`), or FP32 tables and rows (`nembed_ln_f32`).
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for a buffer that does not match `shape` (`d` even, at most
    /// [`MAX_D`], every table whole rows of `d`); a launch error.
    pub fn launch<T: Act>(
        &self,
        stream: &CudaStream,
        (inputs, tables): (EmbedIds<'_>, EmbedTables<'_, T>),
        out: &mut CudaViewMut<'_, T>,
        shape: EmbedShape,
    ) -> Result<(), Error> {
        let EmbedShape { batch, seq, d, .. } = shape;
        words("nembed d", d)?;
        if d == 0 || d > MAX_D {
            return Err(Error::BufferLength {
                context: "nembed d, 2 to 1024",
                expected: MAX_D,
                actual: d,
            });
        }
        let rows = element_count("nembed", &[batch, seq])?;
        check_len("nembed ids", rows, inputs.ids.len())?;
        check_len("nembed lens", batch, inputs.lens.len())?;
        check_len(
            "nembed out",
            element_count("nembed", &[rows, d])?,
            out.len(),
        )?;
        check_len("nembed w", d, tables.w.len())?;
        check_len("nembed b", d, tables.b.len())?;
        if table_rows("nembed word table", tables.word.len(), d)? == 0 {
            return Err(Error::BufferLength {
                context: "nembed word table",
                expected: d,
                actual: 0,
            });
        }
        // An absent table or id list is an empty view of a present buffer: the kernel reads a
        // zero length as "none".
        let pos = tables
            .pos
            .map_or_else(|| tables.word.slice(0..0), |p| p.slice(..));
        let types = tables
            .types
            .map_or_else(|| tables.word.slice(0..0), |t| t.slice(..));
        let type_ids = match inputs.type_ids {
            Some(ids) => {
                check_len("nembed type ids", rows, ids.len())?;
                ids.slice(..)
            }
            None => inputs.ids.slice(0..0),
        };
        table_rows("nembed position table", pos.len(), d)?;
        table_rows("nembed type table", types.len(), d)?;
        if rows == 0 {
            return Ok(());
        }
        let lens: [u64; 9] = [
            inputs.ids.len() as u64,
            inputs.lens.len() as u64,
            tables.word.len() as u64,
            pos.len() as u64,
            type_ids.len() as u64,
            types.len() as u64,
            d as u64,
            d as u64,
            out.len() as u64,
        ];
        let (d32, seq32) = (u32_of("d", d)?, u32_of("seq", seq)?);
        let pad_position = shape.pad_position.unwrap_or(-1);
        let mask_out = u32::from(shape.mask_padded);
        let grid = LaunchConfig {
            grid_dim: (u32_of("rows", rows)?, 1, 1),
            block_dim: (ROW_THREADS, 1, 1),
            shared_mem_bytes: 0,
        };
        let function = if T::FP32 {
            &self.function_f32
        } else {
            &self.function
        };
        let mut launch = stream.launch_builder(function);
        launch
            .arg(inputs.ids)
            .arg(&lens[0])
            .arg(inputs.lens)
            .arg(&lens[1])
            .arg(tables.word)
            .arg(&lens[2])
            .arg(&pos)
            .arg(&lens[3])
            .arg(&type_ids)
            .arg(&lens[4])
            .arg(&types)
            .arg(&lens[5])
            .arg(tables.w)
            .arg(&lens[6])
            .arg(tables.b)
            .arg(&lens[7])
            .arg(out)
            .arg(&lens[8])
            .arg(&d32)
            .arg(&seq32)
            .arg(&shape.pos_offset)
            .arg(&pad_position)
            .arg(&shape.eps)
            .arg(&mask_out);
        // SAFETY: `nembed_ln(ids: &[i32], lens: &[u32], word: &[T], pos: &[T],
        // type_ids: &[i32], type_table: &[T], w: &[T], b: &[T], out: DisjointSlice<T>,
        // d: u32, seq: u32, pos_offset: i32, pad_position: i32, eps: f32, mask_out: u32)`, each
        // slice as pointer and u64 length. `ids`, `lens`, `out`, `w`, `b` match the shape; the
        // tables are whole rows of even `d <= MAX_D` (the kernel's shared row), and the kernel
        // bounds every id, type and position by its table's length; one block of ROW_THREADS (a
        // multiple of 32) per row. `T` is `u16` for `nembed_ln`, `f32` for `nembed_ln_f32`.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }
}
