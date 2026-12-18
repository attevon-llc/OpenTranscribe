//! Launchers of the `wenc` and `wgelu` areas: the encoder glue around the GEMMs and the exact
//! GELU (rows 1-7 and 9). Host references: [`crate::reference::enc`].

use cudakit::cudarc::driver::{
    CudaFunction, CudaStream, CudaView, CudaViewMut, LaunchConfig, PushKernelArg,
};
use cudakit::{Error, check_len, element_count};

use super::launch::{elements, u32_of, words};
use super::{WhisperArea, WhisperKernels};
use crate::xkv::XkvLayout;

/// The `wenc` entry points the host looks up.
pub(crate) const ENC_ENTRIES: &[&str] = &[
    IM2COL1,
    IM2COL2,
    ADD_POS,
    LAYERNORM,
    ADD_LAYERNORM,
    FILL_BIAS,
    XKV_PACK,
    super::q8::ROWS,
    super::q8::DEQUANT,
    SOFTMAX_ROWS,
];

const IM2COL1: &str = "wenc_im2col1";
const IM2COL2: &str = "wenc_im2col2";
const ADD_POS: &str = "wenc_add_pos";
const LAYERNORM: &str = "wenc_layernorm";
const ADD_LAYERNORM: &str = "wenc_add_layernorm";
const FILL_BIAS: &str = "wenc_fill_bias";
const XKV_PACK: &str = "wenc_xkv_pack";
const SOFTMAX_ROWS: &str = "wenc_softmax_rows";

/// Threads per block of the layer-norm kernels (mimizuku's 128): one block per row.
pub(crate) const ROW_THREADS: u32 = 128;

/// The layer-norm epsilon of every Whisper `nn.LayerNorm`; other models pass their own
/// ([`Norm::eps`]).
pub(crate) const LN_EPS: f32 = 1e-5;

/// A convolution's im2col: `batch` windows of `channels` input channels over `frames` frames.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct Im2col {
    /// Windows in the batch.
    pub batch: usize,
    /// Input channels: `n_mels` for conv1, `d` for conv2.
    pub channels: usize,
    /// Input frames per window (3,000).
    pub frames: usize,
}

/// A layer norm's FP16 weight and bias, `[d]` each, and its epsilon.
#[derive(Debug, Clone, Copy)]
pub struct Norm<'a> {
    /// The weight.
    pub w: &'a CudaView<'a, u16>,
    /// The bias.
    pub b: &'a CudaView<'a, u16>,
    /// The epsilon added to the variance: `LN_EPS` for Whisper, the model config's
    /// `layer_norm_eps` otherwise (1e-12 for BERT, 1e-7 for DeBERTa-v2).
    pub eps: f32,
}

/// One `wenc_xkv_pack` call: which decoder layer goes to which slots.
#[derive(Debug, Clone, Copy)]
pub(crate) struct XkvPack<'a> {
    /// The slot of each window, on the device (the lane's `xslot`).
    pub slots: &'a CudaView<'a, i32>,
    /// The slot buffer's geometry.
    pub layout: XkvLayout,
    /// The decoder layer the GEMM output belongs to.
    pub layer: usize,
}

/// The sinusoidal position table `wenc_add_pos` adds, `[period, d]` or longer.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Positions<'a> {
    /// The table.
    pub table: &'a CudaView<'a, u16>,
    /// Model width, even.
    pub d: usize,
    /// Rows of the table one window uses (1,500): row `r` of `x` adds row `r mod period`.
    pub period: usize,
}

/// The `wenc` kernels: the encoder glue around the GEMMs. Host references:
/// [`crate::reference::enc`]. Every method queues one launch on `stream` after checking each
/// buffer against the shape, because the kernels index unchecked.
#[derive(Debug)]
pub struct EncoderGlue {
    im2col1: CudaFunction,
    im2col2: CudaFunction,
    add_pos: CudaFunction,
    layernorm: CudaFunction,
    add_layernorm: CudaFunction,
    fill_bias: CudaFunction,
    xkv_pack: CudaFunction,
    softmax_rows: CudaFunction,
}

/// The FP16 buffer length of a view, in `u32` words for the kernels that walk pairs.
fn len_words(context: &'static str, len: usize) -> Result<u64, Error> {
    words(context, len)
}

impl EncoderGlue {
    /// Loads the `wenc` area through any runtime that carries it ([`WhisperArea`]).
    ///
    /// # Errors
    ///
    /// cudakit's error when the area is not compiled in or not built for this device.
    pub fn load<K: WhisperArea>(runtime: &cudakit::Runtime<K>) -> Result<Self, Error> {
        let kernels = runtime.load_embedded(K::whisper(WhisperKernels::Enc))?;
        Ok(Self {
            im2col1: kernels.function(IM2COL1)?,
            im2col2: kernels.function(IM2COL2)?,
            add_pos: kernels.function(ADD_POS)?,
            layernorm: kernels.function(LAYERNORM)?,
            add_layernorm: kernels.function(ADD_LAYERNORM)?,
            fill_bias: kernels.function(FILL_BIAS)?,
            xkv_pack: kernels.function(XKV_PACK)?,
            softmax_rows: kernels.function(SOFTMAX_ROWS)?,
        })
    }

    /// The row softmax of the unfused encoder attention: `probs` (FP16) of `scores` (FP32),
    /// both `[rows, cols]`, one block of [`ROW_THREADS`] per row.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for mismatched buffers; a launch error.
    pub(crate) fn softmax_rows(
        &self,
        stream: &CudaStream,
        scores: &CudaView<'_, f32>,
        probs: &mut CudaViewMut<'_, u16>,
        cols: usize,
    ) -> Result<(), Error> {
        let rows = rows_of("softmax scores", scores.len(), cols)?;
        check_len("softmax probabilities", scores.len(), probs.len())?;
        let (scores_len, probs_len) = (scores.len() as u64, probs.len() as u64);
        let cols32 = u32_of("cols", cols)?;
        let grid = row_grid(rows)?;
        let mut launch = stream.launch_builder(&self.softmax_rows);
        launch
            .arg(scores)
            .arg(&scores_len)
            .arg(probs)
            .arg(&probs_len)
            .arg(&cols32);
        // SAFETY: `wenc_softmax_rows(scores: &[f32], probs: DisjointSlice<u16>, cols: u32)`,
        // each slice as pointer and u64 length; both hold `rows · cols` values, one block of
        // ROW_THREADS (a multiple of 32) per row.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }

    /// conv1's GEMM operand: `mel` `[batch, n_mels, frames]` to `x`
    /// `[batch · frames, 3 · n_mels]`, tap-major.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for a buffer that does not match `shape`; a launch error.
    pub(crate) fn im2col1(
        &self,
        stream: &CudaStream,
        mel: &CudaView<'_, u16>,
        x: &mut CudaViewMut<'_, u16>,
        shape: Im2col,
    ) -> Result<(), Error> {
        let Im2col {
            batch,
            channels,
            frames,
        } = shape;
        check_len(
            "im2col1 mel",
            element_count("im2col1", &[batch, channels, frames])?,
            mel.len(),
        )?;
        check_len(
            "im2col1 out",
            element_count("im2col1", &[batch, frames, 3 * channels])?,
            x.len(),
        )?;
        let (mel_len, x_len) = (mel.len() as u64, x.len() as u64);
        let (channels, frames) = (u32_of("n_mels", channels)?, u32_of("frames", frames)?);
        let grid = elements("im2col1", x.len())?;
        let mut launch = stream.launch_builder(&self.im2col1);
        launch
            .arg(mel)
            .arg(&mel_len)
            .arg(x)
            .arg(&x_len)
            .arg(&channels)
            .arg(&frames);
        // SAFETY: `wenc_im2col1(mel: &[u16], x: DisjointSlice<u16>, n_mels: u32, frames: u32)`,
        // each slice as pointer and u64 length; both lengths were checked against the shape,
        // and the grid covers `x.len()` threads, one element each.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }

    /// conv2's GEMM operand: conv1's output `h1` `[batch · frames, d]` to `x`
    /// `[batch · ceil(frames / 2), 3d]`, tap-major; `d` even.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for a buffer that does not match `shape`; a launch error.
    pub(crate) fn im2col2(
        &self,
        stream: &CudaStream,
        h1: &CudaView<'_, u16>,
        x: &mut CudaViewMut<'_, u16>,
        shape: Im2col,
    ) -> Result<(), Error> {
        let Im2col {
            batch,
            channels: d,
            frames,
        } = shape;
        let positions = frames.div_ceil(2);
        check_len(
            "im2col2 input",
            element_count("im2col2", &[batch, frames, d])?,
            h1.len(),
        )?;
        check_len(
            "im2col2 out",
            element_count("im2col2", &[batch, positions, 3 * d])?,
            x.len(),
        )?;
        let (h1_words, x_words) = (
            len_words("im2col2 d", h1.len())?,
            len_words("im2col2 d", x.len())?,
        );
        words("im2col2 d", d)?;
        let (d32, frames) = (u32_of("d", d)?, u32_of("frames", frames)?);
        let grid = elements("im2col2", x.len() / 2)?;
        let mut launch = stream.launch_builder(&self.im2col2);
        launch
            .arg(h1)
            .arg(&h1_words)
            .arg(x)
            .arg(&x_words)
            .arg(&d32)
            .arg(&frames);
        // SAFETY: `wenc_im2col2(h1: &[u32], x: DisjointSlice<u32>, d: u32, frames: u32)`, the
        // FP16 buffers passed with their lengths in words (`d` even, checked); lengths match the
        // shape and the grid covers one thread per word of `x`.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }

    /// `x[r] = round(x[r] + table[r mod period])` over `x` `[rows, d]`.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] when `x` is not whole rows or `pos` too short; a launch error.
    pub(crate) fn add_pos(
        &self,
        stream: &CudaStream,
        x: &mut CudaViewMut<'_, u16>,
        positions: Positions<'_>,
    ) -> Result<(), Error> {
        let Positions {
            table: pos,
            d,
            period,
        } = positions;
        rows_of("add_pos input", x.len(), d)?;
        if pos.len() < element_count("add_pos table", &[period, d])? || period == 0 {
            return Err(Error::BufferLength {
                context: "add_pos table",
                expected: period.max(1) * d,
                actual: pos.len(),
            });
        }
        let (x_words, pos_words) = (
            len_words("add_pos d", x.len())?,
            len_words("add_pos d", pos.len())?,
        );
        words("add_pos d", d)?;
        let (d32, period32) = (u32_of("d", d)?, u32_of("period", period)?);
        let grid = elements("add_pos", x.len() / 2)?;
        let mut launch = stream.launch_builder(&self.add_pos);
        launch
            .arg(x)
            .arg(&x_words)
            .arg(pos)
            .arg(&pos_words)
            .arg(&d32)
            .arg(&period32);
        // SAFETY: `wenc_add_pos(x: DisjointSlice<u32>, pos: &[u32], d: u32, period: u32)`, the
        // buffers in words; `x` is whole rows of even `d`, `pos` holds `period` rows, so every
        // `pos` word read is inside it; one thread per word of `x`.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }

    /// Layer norm of every row of `x` (`[rows, d]`, `d` = `norm.w.len()`, even) into `out`.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for mismatched buffers; a launch error.
    pub fn layernorm(
        &self,
        stream: &CudaStream,
        x: &CudaView<'_, u16>,
        norm: Norm<'_>,
        out: &mut CudaViewMut<'_, u16>,
    ) -> Result<(), Error> {
        let d = norm.w.len();
        let rows = rows_of("layernorm input", x.len(), d)?;
        check_len("layernorm bias", d, norm.b.len())?;
        check_len("layernorm output", x.len(), out.len())?;
        let (x_words, d_words) = (
            len_words("layernorm d", x.len())?,
            len_words("layernorm d", d)?,
        );
        let d32 = u32_of("d", d)?;
        let grid = row_grid(rows)?;
        let mut launch = stream.launch_builder(&self.layernorm);
        launch
            .arg(x)
            .arg(&x_words)
            .arg(norm.w)
            .arg(&d_words)
            .arg(norm.b)
            .arg(&d_words)
            .arg(out)
            .arg(&x_words)
            .arg(&d32)
            .arg(&norm.eps);
        // SAFETY: `wenc_layernorm(x: &[u32], w: &[u32], b: &[u32], out: DisjointSlice<u32>,
        // d: u32, eps: f32)`, buffers in words; `x` and `out` are `rows` whole rows of even `d`,
        // `w` and `b` one row; one block of ROW_THREADS (a multiple of 32) per row.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }

    /// The fused residual and layer norm, in place: `x = round(x + dx)`, then
    /// `dx = layernorm(x)`; both `[rows, d]`, `d` = `norm.w.len()`, even.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for mismatched buffers; a launch error.
    pub fn add_layernorm(
        &self,
        stream: &CudaStream,
        x: &mut CudaViewMut<'_, u16>,
        dx: &mut CudaViewMut<'_, u16>,
        norm: Norm<'_>,
    ) -> Result<(), Error> {
        let d = norm.w.len();
        let rows = rows_of("add_layernorm input", x.len(), d)?;
        check_len("add_layernorm bias", d, norm.b.len())?;
        check_len("add_layernorm delta", x.len(), dx.len())?;
        let (x_words, d_words) = (
            len_words("add_layernorm d", x.len())?,
            len_words("add_layernorm d", d)?,
        );
        let d32 = u32_of("d", d)?;
        let grid = row_grid(rows)?;
        let mut launch = stream.launch_builder(&self.add_layernorm);
        launch
            .arg(x)
            .arg(&x_words)
            .arg(dx)
            .arg(&x_words)
            .arg(norm.w)
            .arg(&d_words)
            .arg(norm.b)
            .arg(&d_words)
            .arg(&d32)
            .arg(&norm.eps);
        // SAFETY: `wenc_add_layernorm(x: DisjointSlice<u32>, dx: DisjointSlice<u32>, w: &[u32],
        // b: &[u32], d: u32, eps: f32)`, buffers in words; `x` and `dx` are distinct views (two
        // `&mut` borrows) of `rows` whole rows of even `d`; one block per row.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }

    /// Writes `bias` (`[n]`, `n` even) into the first `n` columns of every row of `y`
    /// (`[rows, ld]`, `ld` even and at least `n`), so a GEMM with β = 1 adds onto it.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for mismatched buffers; a launch error.
    pub fn fill_bias(
        &self,
        stream: &CudaStream,
        y: &mut CudaViewMut<'_, u16>,
        bias: &CudaView<'_, u16>,
        ld: usize,
    ) -> Result<(), Error> {
        let n = bias.len();
        let rows = rows_of("fill_bias output", y.len(), ld)?;
        if n > ld {
            return Err(Error::BufferLength {
                context: "fill_bias bias wider than a row",
                expected: ld,
                actual: n,
            });
        }
        let (y_words, bias_words) = (
            len_words("fill_bias ld", y.len())?,
            len_words("fill_bias n", n)?,
        );
        words("fill_bias ld", ld)?;
        let (rows32, n32, ld32) = (u32_of("rows", rows)?, u32_of("n", n)?, u32_of("ld", ld)?);
        let grid = elements("fill_bias", rows * n / 2)?;
        let mut launch = stream.launch_builder(&self.fill_bias);
        launch
            .arg(y)
            .arg(&y_words)
            .arg(bias)
            .arg(&bias_words)
            .arg(&rows32)
            .arg(&n32)
            .arg(&ld32);
        // SAFETY: `wenc_fill_bias(y: DisjointSlice<u32>, bias: &[u32], rows: u32, n: u32,
        // ld: u32)`, buffers in words; `y` holds `rows · ld` values with even `ld >= n`, so every
        // word written (`r · ld / 2 + c`, `c < n / 2`) is inside it.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }

    /// Packs one decoder layer's cross K/V GEMM output `src` (`[windows · frames, 2d]`) into
    /// slot `pack.slots[g]` of `xkv` for window `g` (one device entry per window). A
    /// slot outside `xkv` writes nothing; the slots of one call must be distinct.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for mismatched buffers; a launch error.
    pub(crate) fn xkv_pack(
        &self,
        stream: &CudaStream,
        src: &CudaView<'_, u16>,
        xkv: &mut CudaViewMut<'_, u16>,
        pack: XkvPack<'_>,
    ) -> Result<(), Error> {
        let XkvPack {
            slots,
            layout,
            layer,
        } = pack;
        let d = layout.heads * layout.head_dim;
        if layout.head_dim != 64 || layer >= layout.layers {
            return Err(Error::BufferLength {
                context: "xkv_pack head_dim 64 and layer < layers",
                expected: 64,
                actual: layout.head_dim,
            });
        }
        check_len(
            "xkv_pack source",
            element_count("xkv_pack", &[slots.len(), layout.frames, 2 * d])?,
            src.len(),
        )?;
        check_len(
            "xkv_pack slots",
            layout.slots * layout.slot_elements(),
            xkv.len(),
        )?;
        let (src_words, xkv_words, slot_count) = (
            len_words("xkv_pack", src.len())?,
            len_words("xkv_pack", xkv.len())?,
            slots.len() as u64,
        );
        let (d32, layer32) = (u32_of("d", d)?, u32_of("layer", layer)?);
        let (layers32, frames32) = (
            u32_of("layers", layout.layers)?,
            u32_of("frames", layout.frames)?,
        );
        let grid = elements("xkv_pack", src.len() / 2)?;
        let mut launch = stream.launch_builder(&self.xkv_pack);
        launch
            .arg(src)
            .arg(&src_words)
            .arg(slots)
            .arg(&slot_count)
            .arg(xkv)
            .arg(&xkv_words)
            .arg(&d32)
            .arg(&layer32)
            .arg(&layers32)
            .arg(&frames32);
        // SAFETY: `wenc_xkv_pack(src: &[u32], slots: &[i32], xkv: DisjointSlice<u32>, d: u32,
        // layer: u32, layers: u32, frames: u32)`, FP16 buffers in words; `src` holds one window
        // of `frames` rows of `2d` per slot entry, so `slots[g]` is read in bounds; the kernel
        // drops any write outside `xkv`.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }
}

/// The rows of a `[rows, width]` buffer of `len` values.
fn rows_of(context: &'static str, len: usize, width: usize) -> Result<usize, Error> {
    if width == 0 || !len.is_multiple_of(width) {
        return Err(Error::BufferLength {
            context,
            expected: width.max(1) * len.div_ceil(width.max(1)),
            actual: len,
        });
    }
    Ok(len / width)
}

/// One block of [`ROW_THREADS`] per row.
fn row_grid(rows: usize) -> Result<LaunchConfig, Error> {
    Ok(LaunchConfig {
        grid_dim: (u32_of("rows", rows)?.max(1), 1, 1),
        block_dim: (ROW_THREADS, 1, 1),
        shared_mem_bytes: 0,
    })
}

/// The `wgelu` entry points the host looks up.
pub(crate) const GELU_ENTRIES: &[&str] = &[GELU_ERF];

/// Exact-erf GELU in place over FP16 pairs.
const GELU_ERF: &str = "wgelu_erf";

/// The exact GELU, `nn.GELU()`, in place over FP16 activations.
///
/// The kernel calls libdevice's `erff` in PyTorch's FP32 expression and rounds once, so it is
/// PyTorch's GELU bit for bit; why it is its own area is in the kernel's docs
/// (`engine/kernels/ot-whisper-kernels/src/wgelu.rs`).
#[derive(Debug)]
pub struct Gelu {
    function: CudaFunction,
}

impl Gelu {
    /// Loads the `wgelu` area through any runtime that carries it ([`WhisperArea`]).
    ///
    /// # Errors
    ///
    /// cudakit's error when the area is not compiled in or not built for this device.
    pub fn load<K: WhisperArea>(runtime: &cudakit::Runtime<K>) -> Result<Self, Error> {
        let kernels = runtime.load_embedded(K::whisper(WhisperKernels::Gelu))?;
        Ok(Self {
            function: kernels.function(GELU_ERF)?,
        })
    }

    /// Queues GELU over `x` (FP16 bits, an even number of values) on `stream`.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for an odd length; the driver's error when the launch fails.
    pub fn launch(&self, stream: &CudaStream, x: &mut CudaViewMut<'_, u16>) -> Result<(), Error> {
        let count = words("gelu input", x.len())?;
        let grid = elements("gelu words", x.len() / 2)?;
        let mut launch = stream.launch_builder(&self.function);
        launch.arg(x).arg(&count);
        // SAFETY: `wgelu_erf(x: DisjointSlice<u32>)` in cuda-oxide's ABI is a device pointer and a
        // u64 length in u32 words: `x` holds `2 · count` FP16 values, 4-byte aligned like every
        // view of an FP16 buffer at an even offset, and each thread touches only word `index`.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }
}
