//! Launchers of the `wmel` area: the device log-mel (rows 26-28). Host
//! reference: [`crate::reference::mel`]; the runtime that chains them: [`crate::mel::device`].

use std::sync::Arc;

use cudakit::cudarc::driver::{
    CudaFunction, CudaSlice, CudaStream, CudaView, CudaViewMut, DevicePtr, LaunchConfig,
    PushKernelArg,
};
use cudakit::{Error, check_len};

use super::launch::{elements, u32_of};
use super::{WhisperKernels, WhisperRuntime};
use crate::mel::bank::{BASIS_ROWS, SparseMel};
use crate::mel::{BINS, FRAMES, MelError, N_FFT, ROWS_PER_WINDOW, WindowFrames};

/// The `wmel` entry points the host looks up.
pub(crate) const ENTRIES: &[&str] = &[FRAMES_ENTRY, POWER_MEL_LOG, RANGE];

const FRAMES_ENTRY: &str = "wmel_frames";
const POWER_MEL_LOG: &str = "wmel_power_mel_log";
const RANGE: &str = "wmel_range";

/// Threads per block of `wmel_power_mel_log`: one block per frame, a thread per mel bin up to
/// 128 (large-v3's count).
pub(crate) const MEL_THREADS: u32 = 128;
/// Threads per block of `wmel_range`: one block per mel row of a window.
pub(crate) const RANGE_THREADS: u32 = 256;
/// `u32` words of a window's geometry row: samples, padded length, max frames, kept frames.
const TABLE_WORDS: usize = 4;

/// s16 PCM pages on the device and the page size: sample `s` is element `s % page_samples` of page
/// `s / page_samples`. Every page but the last holds exactly `page_samples` samples (DevicePcm's
/// pages).
#[derive(Debug, Clone, Copy)]
pub struct PcmPages<'a> {
    /// The pages, in sample order.
    pub pages: &'a [CudaView<'a, i16>],
    /// Samples per full page.
    pub page_samples: usize,
}

impl PcmPages<'_> {
    /// Samples the pages hold.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] when a page other than the last is not full, or the last is
    /// longer than a page.
    pub(crate) fn samples(&self) -> Result<u64, Error> {
        let mut total = 0u64;
        for (i, page) in self.pages.iter().enumerate() {
            let last = i + 1 == self.pages.len();
            if (!last && page.len() != self.page_samples) || page.len() > self.page_samples {
                return Err(Error::BufferLength {
                    context: "PCM page",
                    expected: self.page_samples,
                    actual: page.len(),
                });
            }
            total += page.len() as u64;
        }
        Ok(total)
    }
}

/// One window placed in the PCM, with its frames in the batch's padding mode.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct PlacedWindow {
    /// First sample, counted from page 0.
    pub start: u64,
    /// Samples of the window.
    pub samples: usize,
    /// Its frames.
    pub frames: WindowFrames,
}

/// The batch's control tables on the device: the page addresses, each window's start and its
/// geometry row. Written by [`MelKernels::frames`] from validated host values, read by every
/// `wmel` kernel (nothing that changes per batch is a launch argument).
#[derive(Debug)]
pub(crate) struct MelTables {
    pages: CudaSlice<u64>,
    starts: CudaSlice<u64>,
    table: CudaSlice<u32>,
}

impl MelTables {
    /// Tables for up to `windows` windows over up to `pages` pages.
    ///
    /// # Errors
    ///
    /// A device allocation error.
    pub(crate) fn new(
        stream: &Arc<CudaStream>,
        windows: usize,
        pages: usize,
    ) -> Result<Self, Error> {
        Ok(Self {
            pages: stream.alloc_zeros(pages)?,
            starts: stream.alloc_zeros(windows)?,
            table: stream.alloc_zeros(windows * TABLE_WORDS)?,
        })
    }
}

/// The geometry rows of a batch, as the kernels read them.
#[derive(Debug)]
pub(crate) struct Tables<'a> {
    table: CudaView<'a, u32>,
}

/// What `wmel_frames` cuts: windows placed in PCM pages.
#[derive(Debug, Clone, Copy)]
pub(crate) struct FrameBatch<'a> {
    /// The pages.
    pub pcm: &'a PcmPages<'a>,
    /// The windows, in batch order.
    pub windows: &'a [PlacedWindow],
}

/// The inputs of `wmel_power_mel_log`.
#[derive(Debug, Clone, Copy)]
pub(crate) struct PowerInput<'a> {
    /// The product `[windows · 3001][400]`.
    pub spec: &'a CudaView<'a, f32>,
    /// The filterbank.
    pub filters: &'a MelFilters,
    /// The batch's geometry rows.
    pub tables: &'a Tables<'a>,
}

/// The inputs of `wmel_range`.
#[derive(Debug, Clone, Copy)]
pub(crate) struct RangeInput<'a> {
    /// The `log10` energies `[windows][n_mels][3001]`.
    pub logmel: &'a CudaView<'a, f32>,
    /// Each frame's maximum `[windows · 3001]`.
    pub frame_max: &'a CudaView<'a, f32>,
    /// The batch's geometry rows.
    pub tables: &'a Tables<'a>,
}

/// A batch's size.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct MelShape {
    /// Windows in the batch.
    pub windows: usize,
    /// Mel bins.
    pub n_mels: usize,
}

/// The sparse filterbank on the device, uploaded from [`SparseMel`] after checking that every
/// filter's run of bins and weights is inside the tables, which the kernel indexes unchecked.
#[derive(Debug)]
pub(crate) struct MelFilters {
    n_mels: usize,
    first: CudaSlice<u32>,
    count: CudaSlice<u32>,
    offset: CudaSlice<u32>,
    weights: CudaSlice<f32>,
}

impl MelFilters {
    /// Uploads `sparse`.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for a run outside the 201 bins or the weights; a device error.
    pub(crate) fn upload(stream: &Arc<CudaStream>, sparse: &SparseMel) -> Result<Self, Error> {
        let n_mels = sparse.n_mels;
        check_len("mel filter first", n_mels, sparse.first.len())?;
        check_len("mel filter count", n_mels, sparse.count.len())?;
        check_len("mel filter offset", n_mels, sparse.offset.len())?;
        for ((f, c), o) in sparse.first.iter().zip(&sparse.count).zip(&sparse.offset) {
            let (f, c, o) = (*f as usize, *c as usize, *o as usize);
            if f + c > BINS || o + c > sparse.weights.len() {
                return Err(Error::BufferLength {
                    context: "mel filter run",
                    expected: sparse.weights.len().min(BINS),
                    actual: (f + c).max(o + c),
                });
            }
        }
        Ok(Self {
            n_mels,
            first: stream.clone_htod(&sparse.first)?,
            count: stream.clone_htod(&sparse.count)?,
            offset: stream.clone_htod(&sparse.offset)?,
            weights: stream.clone_htod(&sparse.weights)?,
        })
    }
}

/// The `wmel` kernels. Every method checks each buffer against the shape before it queues one
/// launch, because the kernels index unchecked.
#[derive(Debug)]
pub(crate) struct MelKernels {
    frames: CudaFunction,
    power_mel_log: CudaFunction,
    range: CudaFunction,
}

impl MelKernels {
    /// Loads the `wmel` area.
    ///
    /// # Errors
    ///
    /// cudakit's error when the area is not compiled in or not built for this device.
    pub(crate) fn load(runtime: &WhisperRuntime) -> Result<Self, Error> {
        let kernels = runtime.load_embedded(WhisperKernels::Mel)?;
        Ok(Self {
            frames: kernels.function(FRAMES_ENTRY)?,
            power_mel_log: kernels.function(POWER_MEL_LOG)?,
            range: kernels.function(RANGE)?,
        })
    }

    /// Writes the batch's control tables, then frames every window: `frames` is
    /// `[windows · 3001][400]` FP32 raw samples. Returns the geometry rows for the later kernels.
    ///
    /// # Errors
    ///
    /// [`MelError::OutOfRange`] for a window past the PCM; a buffer that does not match; a
    /// device error.
    pub(crate) fn frames<'t>(
        &self,
        stream: &Arc<CudaStream>,
        batch: FrameBatch<'_>,
        tables: &'t mut MelTables,
        frames: &mut CudaViewMut<'_, f32>,
    ) -> Result<Tables<'t>, MelError> {
        let FrameBatch { pcm, windows } = batch;
        let available = pcm.samples()?;
        for (index, w) in windows.iter().enumerate() {
            let end = w.start + w.samples as u64;
            if end > available {
                return Err(MelError::OutOfRange {
                    index,
                    end,
                    available,
                });
            }
        }
        let addresses: Vec<u64> = pcm
            .pages
            .iter()
            .map(|page| page.device_ptr(stream).0)
            .collect();
        let starts: Vec<u64> = windows.iter().map(|w| w.start).collect();
        let rows: Vec<u32> = windows
            .iter()
            .map(|w| {
                Ok([
                    u32_of("window samples", w.samples)?,
                    u32_of("padded samples", w.frames.padded_len)?,
                    u32_of("max frames", w.frames.max_frames)?,
                    u32_of("kept frames", w.frames.out_frames)?,
                ])
            })
            .collect::<Result<Vec<_>, Error>>()?
            .concat();
        check_capacity("mel page table", addresses.len(), tables.pages.len())?;
        check_capacity("mel windows", starts.len(), tables.starts.len())?;
        stream.memcpy_htod(&addresses, &mut tables.pages.slice_mut(..addresses.len()))?;
        stream.memcpy_htod(&starts, &mut tables.starts.slice_mut(..starts.len()))?;
        stream.memcpy_htod(&rows, &mut tables.table.slice_mut(..rows.len()))?;
        check_len(
            "mel frames",
            windows.len() * ROWS_PER_WINDOW * N_FFT,
            frames.len(),
        )?;
        let tables: &'t MelTables = tables;
        let pages = tables.pages.slice(..addresses.len());
        let starts = tables.starts.slice(..starts.len());
        let table = tables.table.slice(..rows.len());
        let (pages_len, starts_len, table_len, frames_len) = (
            pages.len() as u64,
            starts.len() as u64,
            table.len() as u64,
            frames.len() as u64,
        );
        let page_samples = u32_of("page samples", pcm.page_samples)?;
        let rows_per_window = u32_of("rows", ROWS_PER_WINDOW)?;
        let grid = elements("mel frames", frames.len())?;
        let mut launch = stream.launch_builder(&self.frames);
        launch
            .arg(&pages)
            .arg(&pages_len)
            .arg(&starts)
            .arg(&starts_len)
            .arg(&table)
            .arg(&table_len)
            .arg(frames)
            .arg(&frames_len)
            .arg(&page_samples)
            .arg(&rows_per_window);
        // SAFETY: `wmel_frames(pages: &[u64], starts: &[u64], table: &[u32], frames:
        // DisjointSlice<f32>, page_samples: u32, rows: u32)`, each slice as pointer and u64
        // length. Every page address is a live device allocation of `page_samples` samples (the
        // last may be shorter), and every window was checked to end inside the pages, so each
        // sample the kernel reads is inside its page; `frames` holds `windows · rows · 400`
        // elements and the grid covers them, one thread each.
        unsafe { launch.launch(grid) }.map_err(Error::from)?;
        Ok(Tables { table })
    }

    /// Power, mel and `log10` of every frame of the batch: `spec` `[windows · 3001][400]` in,
    /// `logmel` `[windows][n_mels][3001]` and `frame_max` `[windows · 3001]` out.
    ///
    /// # Errors
    ///
    /// A buffer or filterbank that does not match the shape; a launch error.
    pub(crate) fn power_mel_log(
        &self,
        stream: &CudaStream,
        input: PowerInput<'_>,
        (logmel, frame_max): (&mut CudaViewMut<'_, f32>, &mut CudaViewMut<'_, f32>),
        shape: MelShape,
    ) -> Result<(), MelError> {
        let PowerInput {
            spec,
            filters,
            tables,
        } = input;
        let rows = shape.windows * ROWS_PER_WINDOW;
        check_len("mel spectrum", rows * BASIS_ROWS, spec.len())?;
        check_len("mel log", rows * shape.n_mels, logmel.len())?;
        check_len("mel frame max", rows, frame_max.len())?;
        check_len("mel table", shape.windows * TABLE_WORDS, tables.table.len())?;
        check_len("mel filters", shape.n_mels, filters.n_mels)?;
        let lens = [
            spec.len(),
            filters.first.len(),
            filters.count.len(),
            filters.offset.len(),
            filters.weights.len(),
            tables.table.len(),
            logmel.len(),
            frame_max.len(),
        ]
        .map(|len| len as u64);
        let n_mels = u32_of("n_mels", shape.n_mels)?;
        let rows_per_window = u32_of("rows", ROWS_PER_WINDOW)?;
        let config = LaunchConfig {
            grid_dim: (u32_of("mel rows", rows)?, 1, 1),
            block_dim: (MEL_THREADS, 1, 1),
            shared_mem_bytes: 0,
        };
        let mut launch = stream.launch_builder(&self.power_mel_log);
        launch
            .arg(spec)
            .arg(&lens[0])
            .arg(&filters.first)
            .arg(&lens[1])
            .arg(&filters.count)
            .arg(&lens[2])
            .arg(&filters.offset)
            .arg(&lens[3])
            .arg(&filters.weights)
            .arg(&lens[4])
            .arg(&tables.table)
            .arg(&lens[5])
            .arg(logmel)
            .arg(&lens[6])
            .arg(frame_max)
            .arg(&lens[7])
            .arg(&n_mels)
            .arg(&rows_per_window);
        // SAFETY: `wmel_power_mel_log(spec: &[f32], first: &[u32], count: &[u32], offset:
        // &[u32], weights: &[f32], table: &[u32], logmel: DisjointSlice<f32>, frame_max:
        // DisjointSlice<f32>, n_mels: u32, rows: u32)`, each slice as pointer and u64 length;
        // every length was checked against the shape and every filter run against the bins and
        // the weights when `MelFilters` was uploaded; one block per frame row, a multiple of 32 threads.
        unsafe { launch.launch(config) }.map_err(Error::from)?;
        Ok(())
    }

    /// Range and padding: `out` `[windows][n_mels][3000]` FP16 bits.
    ///
    /// # Errors
    ///
    /// A buffer that does not match the shape; a launch error.
    pub(crate) fn range(
        &self,
        stream: &CudaStream,
        input: RangeInput<'_>,
        out: &mut CudaViewMut<'_, u16>,
        shape: MelShape,
    ) -> Result<(), MelError> {
        let RangeInput {
            logmel,
            frame_max,
            tables,
        } = input;
        let rows = shape.windows * ROWS_PER_WINDOW;
        check_len("mel log", rows * shape.n_mels, logmel.len())?;
        check_len("mel frame max", rows, frame_max.len())?;
        check_len("mel table", shape.windows * TABLE_WORDS, tables.table.len())?;
        check_len(
            "mel features",
            shape.windows * shape.n_mels * FRAMES,
            out.len(),
        )?;
        let lens = [logmel.len(), frame_max.len(), tables.table.len(), out.len()].map(|l| l as u64);
        let (n_mels, rows_per_window, frames) = (
            u32_of("n_mels", shape.n_mels)?,
            u32_of("rows", ROWS_PER_WINDOW)?,
            u32_of("frames", FRAMES)?,
        );
        let config = LaunchConfig {
            grid_dim: (
                u32_of("mel range blocks", shape.windows * shape.n_mels)?,
                1,
                1,
            ),
            block_dim: (RANGE_THREADS, 1, 1),
            shared_mem_bytes: 0,
        };
        let mut launch = stream.launch_builder(&self.range);
        launch
            .arg(logmel)
            .arg(&lens[0])
            .arg(frame_max)
            .arg(&lens[1])
            .arg(&tables.table)
            .arg(&lens[2])
            .arg(out)
            .arg(&lens[3])
            .arg(&n_mels)
            .arg(&rows_per_window)
            .arg(&frames);
        // SAFETY: `wmel_range(logmel: &[f32], frame_max: &[f32], table: &[u32], out:
        // DisjointSlice<u16>, n_mels: u32, rows: u32, frames: u32)`, each slice as pointer and
        // u64 length, all checked against the shape; the geometry rows were written by `frames`
        // from validated windows, so `out_frames <= max_frames <= rows`; one block per
        // `(window, mel)`, a multiple of 32 threads.
        unsafe { launch.launch(config) }.map_err(Error::from)?;
        Ok(())
    }
}

/// `needed` entries fit a table of `capacity`.
fn check_capacity(context: &'static str, needed: usize, capacity: usize) -> Result<(), Error> {
    if needed > capacity {
        return Err(Error::BufferLength {
            context,
            expected: capacity,
            actual: needed,
        });
    }
    Ok(())
}
