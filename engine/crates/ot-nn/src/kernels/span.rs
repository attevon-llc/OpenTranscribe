//! Launchers of the `nspan` area: GLiNER's first-sub-token and label gathers and the
//! `SpanMarkerV0` span sum. Host references: [`crate::reference::span`].

use cudakit::cudarc::driver::{
    CudaFunction, CudaStream, CudaView, CudaViewMut, LaunchConfig, PushKernelArg,
};
use cudakit::{Error, check_len, element_count};
use ot_whisper::kernels::launch::{u32_of, words};

use super::{NnKernels, NnRuntime};
use crate::reference::span::MarkerShape;

/// The `nspan` entry points the host looks up.
pub(crate) const ENTRIES: &[&str] = &[FIRST_SUBTOKEN, FIRST_SUBTOKEN_F32, MARKERV0];

const FIRST_SUBTOKEN: &str = "nspan_first_subtoken";
const FIRST_SUBTOKEN_F32: &str = "nspan_first_subtoken_f32";
const MARKERV0: &str = "nspan_markerv0";

/// Threads per block of both kernels (one per word of a row, one per column).
pub(crate) const SPAN_THREADS: u32 = 128;

/// The FP32 inputs of [`SpanKernels::markerv0`]: `A`, `B` `[rows · words, wide]`, the bias
/// `[wide]` and the text lengths in words `[rows]`.
pub(crate) type MarkerInputs<'a, 'b> = (
    &'a CudaView<'b, f32>,
    &'a CudaView<'b, f32>,
    &'a CudaView<'b, f32>,
    &'a CudaView<'b, u32>,
);

/// The `nspan` kernels.
#[derive(Debug)]
pub struct SpanKernels {
    first_subtoken: CudaFunction,
    first_subtoken_f32: CudaFunction,
    markerv0: CudaFunction,
}

fn grid(context: &'static str, columns: usize, rows: usize) -> Result<LaunchConfig, Error> {
    Ok(LaunchConfig {
        grid_dim: (
            u32_of(context, columns.div_ceil(SPAN_THREADS as usize))?,
            u32_of(context, rows)?,
            1,
        ),
        block_dim: (SPAN_THREADS, 1, 1),
        shared_mem_bytes: 0,
    })
}

impl SpanKernels {
    /// Loads the `nspan` area.
    ///
    /// # Errors
    ///
    /// cudakit's error when the area is not compiled in or not built for this device.
    pub fn load(runtime: &NnRuntime) -> Result<Self, Error> {
        let kernels = runtime.load_embedded(NnKernels::Span)?;
        Ok(Self {
            first_subtoken: kernels.function(FIRST_SUBTOKEN)?,
            first_subtoken_f32: kernels.function(FIRST_SUBTOKEN_F32)?,
            markerv0: kernels.function(MARKERV0)?,
        })
    }

    /// `out[r] = x[index[r]]` over FP16 rows of `d` (even): zeros for index -1, NaNs for an
    /// index past `x`.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for an odd `d` or an `out` that is not `index.len()` rows; a
    /// launch error.
    pub fn first_subtoken(
        &self,
        stream: &CudaStream,
        (x, index): (&CudaView<'_, u16>, &CudaView<'_, i32>),
        out: &mut CudaViewMut<'_, u16>,
        d: usize,
    ) -> Result<(), Error> {
        let context = "nspan_first_subtoken";
        // `d` must be even: the kernel moves FP16 pairs.
        words(context, d)?;
        check_len(
            context,
            element_count(context, &[index.len(), d])?,
            out.len(),
        )?;
        if out.is_empty() {
            return Ok(());
        }
        let lens = [
            words(context, x.len())?,
            index.len() as u64,
            words(context, out.len())?,
        ];
        let half32 = u32_of(context, d / 2)?;
        let config = grid(context, d / 2, index.len())?;
        let mut launch = stream.launch_builder(&self.first_subtoken);
        launch
            .arg(x)
            .arg(&lens[0])
            .arg(index)
            .arg(&lens[1])
            .arg(out)
            .arg(&lens[2])
            .arg(&half32);
        // SAFETY: `nspan_first_subtoken(x: &[u32], index: &[i32], out: DisjointSlice<u32>,
        // half_d: u32)`, slices as pointer and u64 length, FP16 buffers in words (`d` even);
        // `out` holds `index.len()` rows of `d / 2` words (checked), the kernel bounds every
        // read of `x` by its length; grid (column blocks, rows), one thread per word of a row.
        unsafe { launch.launch(config) }?;
        Ok(())
    }

    /// [`Self::first_subtoken`] from FP32 rows of `d` (the FP32 mode's encoder output), each
    /// value rounded once to FP16.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for an `out` that is not `index.len()` rows of `d`; a launch
    /// error.
    pub fn first_subtoken_f32(
        &self,
        stream: &CudaStream,
        (x, index): (&CudaView<'_, f32>, &CudaView<'_, i32>),
        out: &mut CudaViewMut<'_, u16>,
        d: usize,
    ) -> Result<(), Error> {
        let context = "nspan_first_subtoken_f32";
        check_len(
            context,
            element_count(context, &[index.len(), d])?,
            out.len(),
        )?;
        if out.is_empty() {
            return Ok(());
        }
        let lens = [x.len() as u64, index.len() as u64, out.len() as u64];
        let d32 = u32_of(context, d)?;
        let config = grid(context, d, index.len())?;
        let mut launch = stream.launch_builder(&self.first_subtoken_f32);
        launch
            .arg(x)
            .arg(&lens[0])
            .arg(index)
            .arg(&lens[1])
            .arg(out)
            .arg(&lens[2])
            .arg(&d32);
        // SAFETY: `nspan_first_subtoken_f32(x: &[f32], index: &[i32], out: DisjointSlice<u16>,
        // d: u32)`, slices as pointer and u64 length; `out` holds `index.len()` rows of `d`
        // (checked), the kernel bounds every read of `x` by its length; grid (column blocks,
        // rows), one thread per value of a row.
        unsafe { launch.launch(config) }?;
        Ok(())
    }

    /// `out[r][s][k] = relu(a[r][s] + b[r][s + k] + bias)` (FP16) for `s + k < lens[r]`, else
    /// zeros, over `shape`.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for a buffer that does not match `shape`; a launch error.
    pub fn markerv0(
        &self,
        stream: &CudaStream,
        (a, b, bias, lens): MarkerInputs<'_, '_>,
        out: &mut CudaViewMut<'_, u16>,
        shape: MarkerShape,
    ) -> Result<(), Error> {
        let context = "nspan_markerv0";
        let MarkerShape {
            rows,
            words,
            max_width,
            wide,
        } = shape;
        let per_word = element_count(context, &[rows, words, wide])?;
        check_len(context, per_word, a.len())?;
        check_len(context, per_word, b.len())?;
        check_len(context, wide, bias.len())?;
        check_len(context, rows, lens.len())?;
        let spans = element_count(context, &[rows, words, max_width])?;
        check_len(context, spans * wide, out.len())?;
        if out.is_empty() {
            return Ok(());
        }
        let len = [a.len(), b.len(), bias.len(), lens.len(), out.len()].map(|n| n as u64);
        let scalars = [
            u32_of(context, words)?,
            u32_of(context, max_width)?,
            u32_of(context, wide)?,
        ];
        let config = grid(context, wide, spans)?;
        let mut launch = stream.launch_builder(&self.markerv0);
        launch
            .arg(a)
            .arg(&len[0])
            .arg(b)
            .arg(&len[1])
            .arg(bias)
            .arg(&len[2])
            .arg(lens)
            .arg(&len[3])
            .arg(out)
            .arg(&len[4]);
        for scalar in &scalars {
            launch.arg(scalar);
        }
        // SAFETY: `nspan_markerv0(a, b, bias: &[f32], lens: &[u32], out: DisjointSlice<u16>,
        // words, max_width, wide: u32)`, slices as pointer and u64 length; every buffer matches
        // `shape` (checked), the kernel clamps each length to `words`, so its reads of `a` and
        // `b` stay inside `rows · words` rows; grid (column blocks, spans), one thread per
        // column of a span.
        unsafe { launch.launch(config) }?;
        Ok(())
    }
}
