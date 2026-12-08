//! The log-mel on the device: s16 PCM pages in, FP16 features `[B][n_mels][3000]` out (D16).
//!
//! Per batch of windows: [`MelKernels::frames`] cuts each window's frames out of the PCM pages,
//! one FP32 cuBLASLt product with the windowed DFT basis gives every bin's real and imaginary
//! part, [`MelKernels::power_mel_log`] the `log10` mel energies and each frame's maximum, and
//! [`MelKernels::range`] the clamp, the scaling and the padding. The features never cross PCIe;
//! what does is the window list and page table, a few bytes per window.
//!
//! Why a GEMM and not cuFFT: cudakit 0.3.0 wraps no FFT (its cudarc has a `cufft` feature it does
//! not enable), cuFFT would add `libcufft.so.12` (236 MB in CUDA 13.5) to the image for one
//! 400-point real transform, and at this size the product is about 1 GFLOP per batch of eight
//! windows on cuBLASLt, which the image already ships. The
//! accuracy is checked on the host first (`reference::mel` tests: the f32 order of operations is
//! within 3e-5 of the f64 reference, against the 1e-3 front-end class); if the kernel leg finds
//! otherwise, plan section 2.4's fallback is an in-kernel FFT.
//!
//! The product runs with FP32 operands and FP32 compute (`Math::Fp32`): TF32 moves log-mel by up
//! to 2.7 (WN-8). Its algorithm is one per product whatever the batch, so a window's features do
//! not depend on its batch neighbours ([`crate::cuda::invariant`]); a log-mel made by
//! [`crate::cuda::DeviceModel::device_mel`] shares the model's plans and its tune file.

use std::sync::Arc;

use cudakit::cudarc::driver::{CudaSlice, CudaView, CudaViewMut};
use cudakit::{Library, Math, Matmul, MatmulPlan, Operands, Scale};

use super::bank::{BASIS_ROWS, SparseMel, dft_basis};
use super::{FRAMES, MelError, N_FFT, PadMode, ROWS_PER_WINDOW, check_mel_bins};
use crate::cuda::invariant::InvariantPlans;
use crate::cuda::rows::{RowSets, Site};
use crate::kernels::WhisperRuntime;
use crate::kernels::mel::{
    FrameBatch, MelFilters, MelKernels, MelShape, MelTables, PcmPages, PlacedWindow, PowerInput,
    RangeInput,
};

/// One window to featurise: `samples` samples from sample `start` of the PCM pages.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct MelWindow {
    /// First sample, counted from the first sample of page 0.
    pub start: u64,
    /// Samples, at most 30 s.
    pub samples: usize,
}

/// One batch: windows of PCM pages, featurised in one padding mode.
#[derive(Debug, Clone, Copy)]
pub struct MelBatch<'a> {
    /// The PCM pages the windows are cut from.
    pub pcm: &'a PcmPages<'a>,
    /// The windows, in output order.
    pub windows: &'a [MelWindow],
    /// Where the padding goes.
    pub mode: PadMode,
}

/// The device log-mel of one mel bin count: its constant tables, kernels and product plans.
#[derive(Debug)]
pub struct DeviceMel {
    kernels: MelKernels,
    n_mels: usize,
    basis: CudaSlice<f32>,
    filters: MelFilters,
    plans: Arc<InvariantPlans>,
}

/// Device buffers for batches of up to `windows` windows over up to `pages` PCM pages; allocate
/// once per batch class and reuse, so a captured graph keeps its addresses.
#[derive(Debug)]
pub struct MelScratch {
    windows: usize,
    tables: MelTables,
    frames: CudaSlice<f32>,
    spec: CudaSlice<f32>,
    logmel: CudaSlice<f32>,
    frame_max: CudaSlice<f32>,
}

impl DeviceMel {
    /// Loads the `wmel` area, uploads the DFT basis and the filterbank of `n_mels` bins, and
    /// prepares cuBLASLt.
    ///
    /// # Errors
    ///
    /// [`MelError::MelBins`]; cudakit's error when the area is not built for this device or a
    /// library does not load.
    pub fn new(runtime: &WhisperRuntime, n_mels: usize) -> Result<Self, MelError> {
        let plans = InvariantPlans::new(RowSets::mel(), None, None);
        Self::with_plans(runtime, n_mels, Arc::new(plans))
    }

    /// [`Self::new`] planning its product through `plans`, as a model's log-mel does.
    ///
    /// # Errors
    ///
    /// As [`Self::new`].
    pub fn with_plans(
        runtime: &WhisperRuntime,
        n_mels: usize,
        plans: Arc<InvariantPlans>,
    ) -> Result<Self, MelError> {
        check_mel_bins(n_mels)?;
        let kernels = MelKernels::load(runtime)?;
        runtime.gpu().prepare(Library::CublasLt)?;
        let stream = runtime.stream();
        let filters = MelFilters::upload(stream, &SparseMel::new(n_mels)?)?;
        Ok(Self {
            kernels,
            n_mels,
            basis: stream.clone_htod(&dft_basis())?,
            filters,
            plans,
        })
    }

    /// Mel bins of the features.
    #[must_use]
    pub fn n_mels(&self) -> usize {
        self.n_mels
    }

    /// Scratch for batches of up to `windows` windows over up to `pages` pages.
    ///
    /// # Errors
    ///
    /// A device allocation error.
    pub fn scratch(
        &self,
        runtime: &WhisperRuntime,
        windows: usize,
        pages: usize,
    ) -> Result<MelScratch, MelError> {
        let stream = runtime.stream();
        let rows = windows.max(1) * ROWS_PER_WINDOW;
        Ok(MelScratch {
            windows: windows.max(1),
            tables: MelTables::new(stream, windows.max(1), pages.max(1))?,
            frames: stream.alloc_zeros(rows * N_FFT)?,
            spec: stream.alloc_zeros(rows * BASIS_ROWS)?,
            logmel: stream.alloc_zeros(rows * self.n_mels)?,
            frame_max: stream.alloc_zeros(rows)?,
        })
    }

    /// Device bytes [`Self::scratch`] allocates for `windows` windows over as many pages, for
    /// the VRAM lease.
    #[must_use]
    pub fn scratch_bytes(windows: usize, n_mels: usize) -> u64 {
        let windows = windows.max(1);
        let rows = windows * ROWS_PER_WINDOW;
        let f32s = rows * (N_FFT + BASIS_ROWS + n_mels + 1);
        (f32s * 4 + windows * (8 + 8 + 16)) as u64
    }

    /// Features of `windows` cut from `pcm`, in `mode`, into `out` `[windows][n_mels][3000]`
    /// FP16 bits, queued on the runtime's stream.
    ///
    /// # Errors
    ///
    /// [`MelError::WindowTooLong`] or [`MelError::OutOfRange`] for a window, a buffer that does
    /// not match the batch, or a device error.
    pub fn run(
        &self,
        runtime: &WhisperRuntime,
        batch: MelBatch<'_>,
        scratch: &mut MelScratch,
        out: &mut CudaViewMut<'_, u16>,
    ) -> Result<(), MelError> {
        let MelBatch { pcm, windows, mode } = batch;
        if windows.len() > scratch.windows {
            return Err(cudakit::Error::BufferLength {
                context: "mel scratch windows",
                expected: scratch.windows,
                actual: windows.len(),
            }
            .into());
        }
        let placed = windows
            .iter()
            .map(|w| {
                Ok(PlacedWindow {
                    start: w.start,
                    frames: mode.frames(w.samples)?,
                    samples: w.samples,
                })
            })
            .collect::<Result<Vec<_>, MelError>>()?;
        let shape = MelShape {
            windows: windows.len(),
            n_mels: self.n_mels,
        };
        if shape.windows == 0 {
            return Ok(());
        }
        let stream = runtime.stream();
        let rows = shape.windows * ROWS_PER_WINDOW;
        let mut frames = scratch.frames.slice_mut(..rows * N_FFT);
        let tables = self.kernels.frames(
            stream,
            FrameBatch {
                pcm,
                windows: &placed,
            },
            &mut scratch.tables,
            &mut frames,
        )?;
        let mut spec = scratch.spec.slice_mut(..rows * BASIS_ROWS);
        self.product(runtime, rows, &frames.as_view(), &mut spec)?;
        let mut logmel = scratch.logmel.slice_mut(..rows * self.n_mels);
        let mut frame_max = scratch.frame_max.slice_mut(..rows);
        self.kernels.power_mel_log(
            stream,
            PowerInput {
                spec: &spec.as_view(),
                filters: &self.filters,
                tables: &tables,
            },
            (&mut logmel, &mut frame_max),
            shape,
        )?;
        self.kernels.range(
            stream,
            RangeInput {
                logmel: &logmel.as_view(),
                frame_max: &frame_max.as_view(),
                tables: &tables,
            },
            out,
            shape,
        )
    }

    /// `spec [rows][400] = frames [rows][400] · basisᵀ`, FP32 with FP32 compute.
    fn product(
        &self,
        runtime: &WhisperRuntime,
        rows: usize,
        frames: &CudaView<'_, f32>,
        spec: &mut CudaViewMut<'_, f32>,
    ) -> Result<(), MelError> {
        let gpu = runtime.gpu();
        let plan: Arc<MatmulPlan> = self.plans.plan(
            gpu,
            Site::Mel,
            Matmul::linear(rows, BASIS_ROWS, N_FFT, Operands::F32(Math::Fp32)),
        )?;
        gpu.matmul(&plan, Scale::OVERWRITE, frames, &self.basis, spec)?;
        Ok(())
    }
}

impl MelScratch {
    /// The frames of the last batch, `[windows · 3001][400]` (rows past a window's frames are
    /// 0.0); for the kernel leg.
    #[must_use]
    pub fn frames(&self) -> CudaView<'_, f32> {
        self.frames.as_view()
    }

    /// The `log10` mel energies of the last batch, `[windows][n_mels][3001]`, defined for each
    /// window's first `max_frames` frames; for the kernel leg.
    #[must_use]
    pub fn log_mel(&self) -> CudaView<'_, f32> {
        self.logmel.as_view()
    }
}

/// The FP16 feature buffer `[windows][n_mels][3000]` a batch fills.
#[must_use]
pub fn features_len(windows: usize, n_mels: usize) -> usize {
    windows * n_mels * FRAMES
}

/// Samples per PCM page the host features upload: 30 s, DevicePcm's page (wave 1 plan section
/// 10.4).
pub const PAGE_SAMPLES: usize = 480_000;

/// Windows per device log-mel batch in [`host_features`].
pub const HOST_FEATURES_BATCH: usize = 16;

/// Features of host windows on the device, read back: each window's s16 PCM laid end to end in
/// pages, one [`MelWindow`] per window, faster-whisper's padding ([`PadMode::FeaturesZero`]),
/// batches of [`HOST_FEATURES_BATCH`]. The FP16 features come back as `f32`
/// `[n_mels][3000]` per window, the decode lane's input until LN-C5 hands it device-resident
/// windows (D16).
///
/// # Errors
///
/// [`MelError::WindowTooLong`] for a window above 30 s, or a device error.
pub fn host_features(
    runtime: &WhisperRuntime,
    mel: &DeviceMel,
    windows: &[Vec<i16>],
) -> Result<Vec<Vec<f32>>, MelError> {
    host_features_padded(runtime, mel, windows, PadMode::FeaturesZero)
}

/// [`host_features`] with the padding `mode` asks for: the batched pipeline's, or the audio
/// zero-padded to 30 s as `openai/whisper` pads it (what a live AlignAtt update decodes, as the
/// reference does).
///
/// # Errors
///
/// As [`host_features`].
pub fn host_features_padded(
    runtime: &WhisperRuntime,
    mel: &DeviceMel,
    windows: &[Vec<i16>],
    mode: PadMode,
) -> Result<Vec<Vec<f32>>, MelError> {
    let stream = runtime.stream();
    let per_window = mel.n_mels() * FRAMES;
    let mut out = Vec::with_capacity(windows.len());
    for batch in windows.chunks(HOST_FEATURES_BATCH) {
        let pcm: Vec<i16> = batch.iter().flatten().copied().collect();
        let mut placed = Vec::with_capacity(batch.len());
        let mut start = 0u64;
        for w in batch {
            placed.push(MelWindow {
                start,
                samples: w.len(),
            });
            start += w.len() as u64;
        }
        let pages = pcm
            .chunks(PAGE_SAMPLES)
            .map(|page| stream.clone_htod(page))
            .collect::<Result<Vec<_>, _>>()?;
        let views: Vec<_> = pages.iter().map(|p| p.as_view()).collect();
        let input = PcmPages {
            pages: &views,
            page_samples: PAGE_SAMPLES,
        };
        let mut scratch = mel.scratch(runtime, batch.len(), pages.len())?;
        let mut features = stream.alloc_zeros::<u16>(features_len(batch.len(), mel.n_mels()))?;
        let batch = MelBatch {
            pcm: &input,
            windows: &placed,
            mode,
        };
        mel.run(runtime, batch, &mut scratch, &mut features.as_view_mut())?;
        let bits = stream.clone_dtoh(&features)?;
        out.extend(bits.chunks_exact(per_window).map(|w| {
            w.iter()
                .map(|b| half::f16::from_bits(*b).to_f32())
                .collect::<Vec<f32>>()
        }));
    }
    Ok(out)
}
