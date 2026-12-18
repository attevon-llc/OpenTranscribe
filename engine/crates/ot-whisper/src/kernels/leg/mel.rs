//! Kernel-leg cases of the `wmel` area.
//!
//! The committed CPU fixture clips (`tests/fixtures/mel/clips/`) are laid end to end in PCM pages
//! of an odd size, so windows start mid-page and straddle page boundaries; each clip is one
//! window. Both padding modes, 80 and 128 mel bins. Each kernel is judged against
//! [`crate::reference::mel`] (f64): the frames bit for bit, the `log10` energies and the features
//! in the normalised domain (class *front end*).

use std::path::Path;

use cudakit::cudarc::driver::CudaSlice;
use half::f16;

use super::{LegError, LegRow, judge};
use crate::kernels::WhisperRuntime;
use crate::kernels::mel::PcmPages;
use crate::mel::device::{DeviceMel, MelBatch, MelWindow, features_len};
use crate::mel::{FRAMES, N_FFT, PadMode, ROWS_PER_WINDOW, reflect, tap_index};
use crate::parity::{ToleranceFile, compare_f32};
use crate::reference::mel as reference;

/// The clips of the leg, from the committed fixture.
const CLIPS: [&str; 6] = [
    "gaps_7s",
    "tones_1s",
    "quiet_chirp_2s",
    "tiny",
    "one_hop",
    "full_30s",
];
/// Page size of the leg: odd, and smaller than a 30 s window, so windows cross pages.
const PAGE_SAMPLES: usize = 100_003;

/// Every `wmel` case.
///
/// # Errors
///
/// [`LegError::Oracle`] when a clip is missing; a device error.
pub(crate) fn rows(
    runtime: &WhisperRuntime,
    tolerances: &ToleranceFile,
    fixtures: &Path,
) -> Result<Vec<LegRow>, LegError> {
    let (pcm, windows) = clips(fixtures)?;
    let stream = runtime.stream();
    let pages: Vec<CudaSlice<i16>> = pcm
        .chunks(PAGE_SAMPLES)
        .map(|page| stream.clone_htod(page))
        .collect::<Result<_, _>>()?;
    let views: Vec<_> = pages.iter().map(CudaSlice::as_view).collect();
    let input = PcmPages {
        pages: &views,
        page_samples: PAGE_SAMPLES,
    };
    let mut rows = Vec::new();
    for n_mels in [80, 128] {
        let mel = DeviceMel::new(runtime, n_mels)?;
        let mut scratch = mel.scratch(runtime, windows.len(), pages.len())?;
        for mode in [PadMode::FeaturesZero, PadMode::AudioZero] {
            let mut out = stream.alloc_zeros::<u16>(features_len(windows.len(), n_mels))?;
            mel.run(
                runtime,
                MelBatch {
                    pcm: &input,
                    windows: &windows,
                    mode,
                },
                &mut scratch,
                &mut out.as_view_mut(),
            )?;
            let frames = stream.clone_dtoh(&scratch.frames())?;
            let log = stream.clone_dtoh(&scratch.log_mel())?;
            let features = stream.clone_dtoh(&out)?;
            let case = format!(
                "{} windows over {PAGE_SAMPLES}-sample pages, {n_mels} mels, {mode:?}",
                windows.len()
            );
            let expected = Expected::new(&pcm, &windows, n_mels, mode)?;
            rows.push(judge(
                "wmel_frames",
                case.clone(),
                compare_f32(
                    &kept(&frames, &expected.frame_rows, N_FFT),
                    &expected.frames,
                )?,
                tolerances,
            )?);
            rows.push(judge(
                "wmel_power_mel_log",
                format!("{case}, log10 / 4"),
                compare_f32(&expected.pick_log(&log), &expected.log)?,
                tolerances,
            )?);
            let device: Vec<f32> = features
                .iter()
                .map(|b| f16::from_bits(*b).to_f32())
                .collect();
            rows.push(judge(
                "wmel_range",
                case,
                compare_f32(&device, &expected.features)?,
                tolerances,
            )?);
        }
    }
    Ok(rows)
}

/// The clips end to end, and one window per clip.
fn clips(fixtures: &Path) -> Result<(Vec<i16>, Vec<MelWindow>), LegError> {
    let mut pcm = Vec::new();
    let mut windows = Vec::new();
    for name in CLIPS {
        let path = fixtures.join(format!("clips/{name}.s16"));
        let bytes = std::fs::read(&path).map_err(|error| LegError::Oracle {
            path: path.clone(),
            reason: format!("{error}; write it with scripts/bench/wn_oracle/oracle_mel.py"),
        })?;
        windows.push(MelWindow {
            start: pcm.len() as u64,
            samples: bytes.len() / 2,
        });
        pcm.extend(
            bytes
                .chunks_exact(2)
                .map(|b| i16::from_le_bytes([b[0], b[1]])),
        );
    }
    Ok((pcm, windows))
}

/// The host side of one batch: frames, `log10 / 4` and features, with the device rows they match.
struct Expected {
    /// Device frame rows that hold a window's frames (`b · 3001 + t`, `t < max_frames`).
    frame_rows: Vec<usize>,
    /// Their samples, `[frame_rows][400]`.
    frames: Vec<f32>,
    /// `(b, m, t)` positions of the `log10` energies the device defines.
    log_at: Vec<usize>,
    /// The reference's `log10` energies there, divided by 4.
    log: Vec<f32>,
    /// The reference's features `[windows][n_mels][3000]`.
    features: Vec<f32>,
}

impl Expected {
    fn new(
        pcm: &[i16],
        windows: &[MelWindow],
        n_mels: usize,
        mode: PadMode,
    ) -> Result<Self, LegError> {
        let mut expected = Self {
            frame_rows: Vec::new(),
            frames: Vec::new(),
            log_at: Vec::new(),
            log: Vec::new(),
            features: Vec::new(),
        };
        for (b, w) in windows.iter().enumerate() {
            let start = w.start as usize;
            let clip = &pcm[start..start + w.samples];
            let power = reference::power(clip, mode)?;
            let frames = power.frames;
            for t in 0..frames.max_frames {
                expected.frame_rows.push(b * ROWS_PER_WINDOW + t);
                expected.frames.extend((0..N_FFT).map(|n| {
                    let j = reflect(tap_index(t, n), frames.padded_len);
                    clip.get(j).map_or(0.0, |s| f32::from(*s) / 32768.0)
                }));
            }
            let log = reference::log_energies(&power, n_mels)?;
            for m in 0..n_mels {
                for t in 0..frames.max_frames {
                    expected.log_at.push((b * n_mels + m) * ROWS_PER_WINDOW + t);
                    expected
                        .log
                        .push((log[m * frames.max_frames + t] / 4.0) as f32);
                }
            }
            expected.features.extend(
                reference::features(&power, n_mels)?
                    .iter()
                    .map(|v| *v as f32),
            );
        }
        debug_assert_eq!(expected.features.len(), windows.len() * n_mels * FRAMES);
        Ok(expected)
    }

    /// The device's `log10` energies at [`Self::log_at`], divided by 4.
    fn pick_log(&self, device: &[f32]) -> Vec<f32> {
        self.log_at.iter().map(|i| device[*i] / 4.0).collect()
    }
}

/// The rows `rows` of a `[_][width]` buffer, concatenated.
fn kept(buffer: &[f32], rows: &[usize], width: usize) -> Vec<f32> {
    rows.iter()
        .flat_map(|r| buffer[r * width..(r + 1) * width].iter().copied())
        .collect()
}
