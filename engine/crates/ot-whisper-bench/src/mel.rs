//! `ot-whisper-bench mel`: the device log-mel of windows of a raw s16 file, checked against the f64
//! host reference (WN plan section 5.4). It uploads the PCM as pages itself, which is what the
//! engine's DevicePcm arena will hand the front end (L1-G2b). [`device_features`] is the same
//! path for `transcribe --device-mel`.

use std::path::{Path, PathBuf};

use ot_whisper::kernels::WhisperRuntime;
use ot_whisper::kernels::mel::PcmPages;
use ot_whisper::mel::device::{DeviceMel, MelBatch, MelWindow, features_len};
use ot_whisper::mel::{FRAMES, MelError, PadMode};
use ot_whisper::reference::mel::log_mel;

/// DevicePcm's page size: 30 s (wave 1 plan section 10.4).
const PAGE_SAMPLES: usize = 480_000;

/// What `mel` was asked to do.
#[derive(Debug)]
pub(crate) struct MelArgs {
    /// Raw little-endian s16 PCM at 16 kHz.
    pub pcm: PathBuf,
    /// Windows as `(start, samples)`.
    pub windows: Vec<(u64, usize)>,
    /// Mel bins.
    pub n_mels: usize,
    /// Padding mode.
    pub mode: PadMode,
    /// Where to write the FP16 features `[windows][n_mels][3000]`, little-endian bits.
    pub out: Option<PathBuf>,
}

/// Why `mel` failed.
#[derive(Debug, thiserror::Error)]
pub(crate) enum MelBenchError {
    /// The PCM or the output file.
    #[error("{path}: {source}")]
    Io {
        /// The file.
        path: PathBuf,
        /// The error.
        source: std::io::Error,
    },
    /// The front end refused or the device failed.
    #[error(transparent)]
    Mel(#[from] MelError),
    /// The card guard refused or the runtime did not open.
    #[error(transparent)]
    Gpu(#[from] crate::gpu::GpuError),
    /// A kernel load or launch failed.
    #[error(transparent)]
    Cuda(#[from] cudakit::Error),
    /// A driver call failed.
    #[error(transparent)]
    Driver(#[from] cudakit::cudarc::driver::DriverError),
}

/// Runs the device log-mel and prints the max-abs against the host reference per window.
///
/// # Errors
///
/// [`MelBenchError`].
pub(crate) fn run(args: &MelArgs) -> Result<(), MelBenchError> {
    let pcm = read_pcm(&args.pcm)?;
    let runtime = crate::gpu::open_runtime()?;
    let stream = runtime.stream();
    let pages = pcm
        .chunks(PAGE_SAMPLES)
        .map(|page| stream.clone_htod(page))
        .collect::<Result<Vec<_>, _>>()?;
    let views: Vec<_> = pages.iter().map(|p| p.as_view()).collect();
    let input = PcmPages {
        pages: &views,
        page_samples: PAGE_SAMPLES,
    };
    let windows: Vec<MelWindow> = args
        .windows
        .iter()
        .map(|(start, samples)| MelWindow {
            start: *start,
            samples: *samples,
        })
        .collect();
    let mel = DeviceMel::new(&runtime, args.n_mels)?;
    let mut scratch = mel.scratch(&runtime, windows.len(), pages.len())?;
    let mut out = stream.alloc_zeros::<u16>(features_len(windows.len(), args.n_mels))?;
    mel.run(
        &runtime,
        MelBatch {
            pcm: &input,
            windows: &windows,
            mode: args.mode,
        },
        &mut scratch,
        &mut out.as_view_mut(),
    )?;
    let features = stream.clone_dtoh(&out)?;
    let per_window = args.n_mels * FRAMES;
    for (w, device) in windows.iter().zip(features.chunks_exact(per_window)) {
        let start = usize::try_from(w.start).unwrap_or(usize::MAX);
        let clip = pcm
            .get(start..start.saturating_add(w.samples))
            .unwrap_or(&[]);
        let reference = log_mel(clip, args.n_mels, args.mode)?;
        let worst = device
            .iter()
            .zip(&reference)
            .map(|(d, r)| (f64::from(half::f16::from_bits(*d)) - r).abs())
            .fold(0.0, f64::max);
        println!(
            "window {}+{}: max-abs {worst:.3e} against the f64 reference",
            w.start, w.samples
        );
    }
    if let Some(path) = &args.out {
        let bytes: Vec<u8> = features.iter().flat_map(|b| b.to_le_bytes()).collect();
        std::fs::write(path, bytes).map_err(|source| MelBenchError::Io {
            path: path.clone(),
            source,
        })?;
    }
    Ok(())
}

/// Raw little-endian s16 samples.
/// Windows featurised on the device in batches of [`DEVICE_BATCH`]: each window's PCM laid end
/// to end in pages, one [`MelWindow`] per window, faster-whisper's padding mode
/// ([`PadMode::FeaturesZero`]). The FP16 features are read back as `f32` for the lane, whose
/// input is host features until LN-C5 hands it device-resident windows (D16).
///
/// # Errors
///
/// A window longer than 30 s, or a device error.
pub(crate) fn device_features(
    runtime: &WhisperRuntime,
    mel: &DeviceMel,
    windows: &[Vec<i16>],
) -> Result<Vec<Vec<f32>>, MelBenchError> {
    let stream = runtime.stream();
    let per_window = mel.n_mels() * FRAMES;
    let mut out = Vec::with_capacity(windows.len());
    for batch in windows.chunks(DEVICE_BATCH) {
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
            mode: PadMode::FeaturesZero,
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

/// Windows per device log-mel batch in `transcribe --device-mel`.
pub(crate) const DEVICE_BATCH: usize = 16;

fn read_pcm(path: &Path) -> Result<Vec<i16>, MelBenchError> {
    let bytes = std::fs::read(path).map_err(|source| MelBenchError::Io {
        path: path.to_owned(),
        source,
    })?;
    Ok(bytes
        .chunks_exact(2)
        .map(|b| i16::from_le_bytes([b[0], b[1]]))
        .collect())
}

/// Parses `START:SAMPLES`.
///
/// # Errors
///
/// A message naming the bad value.
pub(crate) fn parse_window(value: &str) -> Result<(u64, usize), String> {
    let (start, samples) = value
        .split_once(':')
        .ok_or_else(|| format!("{value:?}: expected START:SAMPLES"))?;
    Ok((
        start.parse().map_err(|e| format!("{start:?}: {e}"))?,
        samples.parse().map_err(|e| format!("{samples:?}: {e}"))?,
    ))
}

#[cfg(test)]
mod tests {
    use super::parse_window;

    #[test]
    fn windows_parse_as_start_and_samples() {
        assert_eq!(parse_window("480000:16000"), Ok((480_000, 16_000)));
        assert!(parse_window("12").is_err());
        assert!(parse_window("a:1").is_err());
    }
}
