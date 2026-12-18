//! Launchers of the `nconv` area: the 1-D im2col, the per-channel group norm over time and the
//! grouped positional convolution. Host references: [`crate::reference::conv`].

use cudakit::cudarc::driver::{
    CudaFunction, CudaStream, CudaView, CudaViewMut, LaunchConfig, PushKernelArg,
};
use cudakit::{Error, check_len, element_count};
use ot_whisper::kernels::launch::{elements, u32_of};

use super::{NnKernels, NnRuntime};
use crate::reference::conv::{ChannelNorm, Conv1d, GroupedConv};

/// The `nconv` entry points the host looks up.
pub(crate) const ENTRIES: &[&str] = &[IM2COL, GROUPNORM, GROUPED];

const IM2COL: &str = "nconv_im2col1d";
const GROUPNORM: &str = "nconv_groupnorm_time";
const GROUPED: &str = "nconv_grouped";

/// Threads per `nconv_groupnorm_time` block: 8 warps striding over time.
pub(crate) const NORM_THREADS: u32 = 256;

/// Channels per `nconv_groupnorm_time` block; the kernel's `NORM_CHANNELS`.
const NORM_CHANNELS: usize = 32;

/// The kernel's `GROUPED_FRAMES`, `GROUPED_MAX_CHANNELS` and `GROUPED_THREADS`.
const GROUPED_FRAMES: usize = 64;
/// Most channels per group `nconv_grouped` takes.
pub(crate) const GROUPED_MAX_CHANNELS: usize = 64;
const GROUPED_THREADS: u32 = 256;

/// A channel norm's FP16 weight and bias `[channels]`.
#[derive(Debug, Clone, Copy)]
pub struct ChannelAffine<'a> {
    /// The weight.
    pub w: &'a CudaView<'a, u16>,
    /// The bias.
    pub b: &'a CudaView<'a, u16>,
}

/// The `nconv` kernels. Every method queues one launch on `stream` after checking each buffer
/// against the shape, because the kernels index unchecked.
#[derive(Debug)]
pub struct ConvKernels {
    im2col: CudaFunction,
    groupnorm: CudaFunction,
    grouped: CudaFunction,
}

impl ConvKernels {
    /// Loads the `nconv` area.
    ///
    /// # Errors
    ///
    /// cudakit's error when the area is not compiled in or not built for this device.
    pub fn load(runtime: &NnRuntime) -> Result<Self, Error> {
        let kernels = runtime.load_embedded(NnKernels::Conv)?;
        Ok(Self {
            im2col: kernels.function(IM2COL)?,
            groupnorm: kernels.function(GROUPNORM)?,
            grouped: kernels.function(GROUPED)?,
        })
    }

    /// The GEMM operand of a 1-D convolution: `x` `[batch · frames_in, c_in]` to `cols`
    /// `[batch · frames_out, k · c_in]`, tap-major.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for a buffer that does not match `shape`; a launch error.
    pub fn im2col1d(
        &self,
        stream: &CudaStream,
        x: &CudaView<'_, u16>,
        cols: &mut CudaViewMut<'_, u16>,
        shape: Conv1d,
    ) -> Result<(), Error> {
        let frames_out = shape.frames_out();
        check_len(
            "im2col1d input",
            element_count("im2col1d", &[shape.batch, shape.frames_in, shape.c_in])?,
            x.len(),
        )?;
        check_len(
            "im2col1d output",
            element_count("im2col1d", &[shape.batch, frames_out, shape.k, shape.c_in])?,
            cols.len(),
        )?;
        if cols.is_empty() {
            return Ok(());
        }
        let (x_len, cols_len) = (x.len() as u64, cols.len() as u64);
        let args = [
            u32_of("c_in", shape.c_in)?,
            u32_of("frames_in", shape.frames_in)?,
            u32_of("frames_out", frames_out)?,
            u32_of("k", shape.k)?,
            u32_of("stride", shape.stride)?,
            u32_of("pad", shape.pad)?,
        ];
        let grid = elements("im2col1d", cols.len())?;
        let mut launch = stream.launch_builder(&self.im2col);
        launch.arg(x).arg(&x_len).arg(cols).arg(&cols_len);
        for value in &args {
            launch.arg(value);
        }
        // SAFETY: `nconv_im2col1d(x: &[u16], cols: DisjointSlice<u16>, c_in: u32,
        // frames_in: u32, frames_out: u32, k: u32, stride: u32, pad: u32)`, each slice as
        // pointer and u64 length; both match the shape, so every source index the kernel forms
        // for an in-range tap is inside `x`; one thread per element of `cols`.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }

    /// Group norm with one group per channel over time: `x` and `out` `[batch · frames,
    /// channels]`. `lens` holds each item's valid frames (at most `frames`): the statistics take
    /// no frame past it and the output there is zero.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for mismatched buffers or zero frames; a launch error.
    pub fn groupnorm_time(
        &self,
        stream: &CudaStream,
        (x, affine, lens): (&CudaView<'_, u16>, ChannelAffine<'_>, &CudaView<'_, u32>),
        out: &mut CudaViewMut<'_, u16>,
        shape: ChannelNorm,
    ) -> Result<(), Error> {
        let ChannelNorm {
            batch,
            channels,
            frames,
            eps,
        } = shape;
        let len = element_count("groupnorm", &[batch, frames, channels])?;
        check_len("groupnorm input", len, x.len())?;
        check_len("groupnorm output", len, out.len())?;
        check_len("groupnorm weight", channels, affine.w.len())?;
        check_len("groupnorm bias", channels, affine.b.len())?;
        check_len("groupnorm lengths", batch, lens.len())?;
        if frames == 0 {
            return Err(Error::BufferLength {
                context: "groupnorm frames",
                expected: 1,
                actual: 0,
            });
        }
        if len == 0 {
            return Ok(());
        }
        let lens_len = lens.len() as u64;
        let lens64 = [x.len() as u64, channels as u64, out.len() as u64];
        let (channels32, frames32) = (u32_of("channels", channels)?, u32_of("frames", frames)?);
        let grid = LaunchConfig {
            grid_dim: (
                u32_of("channel tiles", channels.div_ceil(NORM_CHANNELS))?,
                u32_of("items", batch)?,
                1,
            ),
            block_dim: (NORM_THREADS, 1, 1),
            shared_mem_bytes: 0,
        };
        let mut launch = stream.launch_builder(&self.groupnorm);
        launch
            .arg(x)
            .arg(&lens64[0])
            .arg(affine.w)
            .arg(&lens64[1])
            .arg(affine.b)
            .arg(&lens64[1])
            .arg(lens)
            .arg(&lens_len)
            .arg(out)
            .arg(&lens64[2])
            .arg(&channels32)
            .arg(&frames32)
            .arg(&eps);
        // SAFETY: `nconv_groupnorm_time(x: &[u16], w: &[u16], b: &[u16], lens: &[u32], out:
        // DisjointSlice<u16>, channels: u32, frames: u32, eps: f32)`, each slice as pointer and
        // u64 length; `x` and `out` are `batch · frames` rows of `channels`, `w` and `b` one
        // value per channel, `lens` one value per item (the kernel clamps it to `frames`); grid
        // (channel tiles of 32, items), NORM_THREADS threads (8 warps,
        // within the kernel's 32).
        unsafe { launch.launch(grid) }?;
        Ok(())
    }

    /// The grouped convolution with bias: `x` `[batch · frames_in, channels]`, `w`
    /// `[channels, k · cg]` tap-major (weight norm folded), `b` `[channels]`, `out`
    /// `[batch · frames_out, channels]`. `lens` holds each item's valid input frames (at most
    /// `frames_in`): the frames past it read as zero.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] when `channels` is not a multiple of `groups`, a group is wider
    /// than `GROUPED_MAX_CHANNELS`, or a buffer does not match; a launch error.
    pub fn grouped(
        &self,
        stream: &CudaStream,
        (x, w, b, lens): (
            &CudaView<'_, u16>,
            &CudaView<'_, u16>,
            &CudaView<'_, u16>,
            &CudaView<'_, u32>,
        ),
        out: &mut CudaViewMut<'_, u16>,
        shape: GroupedConv,
    ) -> Result<(), Error> {
        let GroupedConv {
            batch,
            channels,
            groups,
            frames_in,
            k,
            pad,
        } = shape;
        if groups == 0 || !channels.is_multiple_of(groups) {
            return Err(Error::BufferLength {
                context: "grouped channels, a multiple of the groups",
                expected: groups.max(1) * channels.div_ceil(groups.max(1)),
                actual: channels,
            });
        }
        let cg = channels / groups;
        if cg > GROUPED_MAX_CHANNELS {
            return Err(Error::BufferLength {
                context: "grouped channels per group, at most 64",
                expected: GROUPED_MAX_CHANNELS,
                actual: cg,
            });
        }
        let frames_out = shape.frames_out();
        check_len(
            "grouped input",
            element_count("grouped", &[batch, frames_in, channels])?,
            x.len(),
        )?;
        check_len(
            "grouped weight",
            element_count("grouped", &[channels, k, cg])?,
            w.len(),
        )?;
        check_len("grouped bias", channels, b.len())?;
        check_len("grouped lengths", batch, lens.len())?;
        check_len(
            "grouped output",
            element_count("grouped", &[batch, frames_out, channels])?,
            out.len(),
        )?;
        if out.is_empty() {
            return Ok(());
        }
        let lens_len = lens.len() as u64;
        let lens64 = [
            x.len() as u64,
            w.len() as u64,
            b.len() as u64,
            out.len() as u64,
        ];
        let args = [
            u32_of("channels", channels)?,
            u32_of("groups", groups)?,
            u32_of("frames_in", frames_in)?,
            u32_of("frames_out", frames_out)?,
            u32_of("k", k)?,
            u32_of("pad", pad)?,
        ];
        let grid = LaunchConfig {
            grid_dim: (
                u32_of("frame tiles", frames_out.div_ceil(GROUPED_FRAMES))?,
                args[1],
                u32_of("items", batch)?,
            ),
            block_dim: (GROUPED_THREADS, 1, 1),
            shared_mem_bytes: 0,
        };
        let mut launch = stream.launch_builder(&self.grouped);
        launch
            .arg(x)
            .arg(&lens64[0])
            .arg(w)
            .arg(&lens64[1])
            .arg(b)
            .arg(&lens64[2])
            .arg(lens)
            .arg(&lens_len)
            .arg(out)
            .arg(&lens64[3]);
        for value in &args {
            launch.arg(value);
        }
        // SAFETY: `nconv_grouped(x: &[u16], w: &[u16], b: &[u16], lens: &[u32], out:
        // DisjointSlice<u16>, channels: u32, groups: u32, frames_in: u32, frames_out: u32,
        // k: u32, pad: u32)`, each slice as pointer and u64 length; all five match the shape
        // (`lens` one value per item, clamped by the kernel to `frames_in`), `cg <= 64` fits the
        // kernel's shared tiles, `frames_out` is at most `frames_in + 2 · pad - k + 1` so every
        // tap it reads is padding or inside `x`; grid (frame tiles of 64, groups, items) with
        // the kernel's 256 threads.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }
}
