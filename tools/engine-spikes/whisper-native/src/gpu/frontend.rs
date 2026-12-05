//! Log-mel features on the device, faster-whisper's `FeatureExtractor` per window
//!
//! frames (reflect-padded, `logmel_frames`) -> FP32 GEMM against the windowed DFT basis ->
//! power (`logmel_power`) -> FP32 GEMM against the mel filters -> `log10` and the window max
//! (`logmel_log`) -> clamp, scale and transpose to the encoder's `[n_mels, 3000]` FP16 input
//! (`logmel_out`). cudakit ships no cuFFT, so the DFT is a GEMM (survey §5 row 3); the CPU
//! reference with the same constants is [`crate::mel`].

use super::Device;
use super::kernels::{Arg, int, long};
use super::mem::{Arena, Buf, write};
use crate::config::MEL_FRAMES;
use crate::error::{Error, Result};
use crate::mel::{N_FFT, N_FREQ, WINDOW_SAMPLES, dft_basis, mel_filters};

/// STFT frames computed per window (`TSTFT` in whisper.cu)
const STFT_ROWS: usize = MEL_FRAMES + 1;

/// Buffers for up to `windows` windows at once
pub struct Frontend {
    basis: Buf<f32>,
    filters: Buf<f32>,
    audio: Buf<f32>,
    lens: Buf<i32>,
    frames: Buf<f32>,
    spec: Buf<f32>,
    power: Buf<f32>,
    mel: Buf<f32>,
    max: Buf<f32>,
    /// The features of the last [`Self::run`]: `[windows][n_mels][3000]` FP16
    pub out: Buf<u16>,
    windows: usize,
    n_mels: usize,
}

impl Frontend {
    /// Device bytes for `windows` windows
    pub fn bytes(windows: usize, n_mels: usize) -> usize {
        let f32s = 2 * N_FREQ * N_FFT
            + n_mels * N_FREQ
            + windows * (WINDOW_SAMPLES + 1 + STFT_ROWS * (N_FFT + 2 * N_FREQ + N_FREQ + n_mels));
        4 * f32s + 2 * windows * n_mels * MEL_FRAMES + 16 * super::mem::ALIGN
    }

    /// Allocates the buffers and uploads the DFT basis and mel filters
    ///
    /// # Errors
    ///
    /// When the arena is too small or an upload fails
    pub fn new(dev: &Device, arena: &mut Arena, windows: usize, n_mels: usize) -> Result<Self> {
        let s = dev.k.stream();
        Ok(Self {
            basis: arena.upload(s, &dft_basis())?,
            filters: arena.upload(s, &mel_filters(n_mels))?,
            audio: arena.take(windows * WINDOW_SAMPLES)?,
            lens: arena.take(windows)?,
            frames: arena.take(windows * STFT_ROWS * N_FFT)?,
            spec: arena.take(windows * STFT_ROWS * 2 * N_FREQ)?,
            power: arena.take(windows * STFT_ROWS * N_FREQ)?,
            mel: arena.take(windows * STFT_ROWS * n_mels)?,
            max: arena.take(windows)?,
            out: arena.take(windows * n_mels * MEL_FRAMES)?,
            windows,
            n_mels,
        })
    }

    /// Features of up to `windows` windows of 16 kHz audio (each at most 30 s) into
    /// [`Self::out`]
    ///
    /// # Errors
    ///
    /// For too many or too long windows, or a failed launch
    pub fn run(&self, dev: &Device, audio: &[&[f32]]) -> Result<()> {
        let n = audio.len();
        if n == 0 || n > self.windows || audio.iter().any(|a| a.len() > WINDOW_SAMPLES) {
            return Err(Error::invalid(format!(
                "front end takes 1..={} windows of at most {WINDOW_SAMPLES} samples",
                self.windows
            )));
        }
        let s = dev.k.stream();
        let mut host = vec![0f32; n * WINDOW_SAMPLES];
        for (i, a) in audio.iter().enumerate() {
            host[i * WINDOW_SAMPLES..i * WINDOW_SAMPLES + a.len()].copy_from_slice(a);
        }
        write(s, self.audio.sub(0, host.len())?, &host)?;
        let lens: Vec<i32> = audio
            .iter()
            .map(|a| i32::try_from(a.len()).unwrap_or(i32::MAX))
            .collect();
        write(s, self.lens.sub(0, n)?, &lens)?;
        let rows = n * STFT_ROWS;
        dev.k.launch1(
            "logmel_frames",
            rows * N_FFT,
            &[
                Arg::P(self.audio.ptr()),
                Arg::P(self.lens.ptr()),
                Arg::P(self.frames.ptr()),
                long(rows * N_FFT),
                long(WINDOW_SAMPLES),
            ],
        )?;
        dev.gemm_f32(self.frames, self.basis, self.spec, rows, 2 * N_FREQ, N_FFT)?;
        dev.k.launch1(
            "logmel_power",
            rows * N_FREQ,
            &[
                Arg::P(self.spec.ptr()),
                Arg::P(self.power.ptr()),
                long(rows * N_FREQ),
            ],
        )?;
        dev.gemm_f32(
            self.power,
            self.filters,
            self.mel,
            rows,
            self.n_mels,
            N_FREQ,
        )?;
        dev.k.launch(
            "logmel_log",
            (u32::try_from(n).unwrap_or(u32::MAX), 1, 1),
            1024,
            0,
            &[
                Arg::P(self.mel.ptr()),
                Arg::P(self.lens.ptr()),
                Arg::P(self.max.ptr()),
                int(self.n_mels)?,
            ],
        )?;
        let total = n * self.n_mels * MEL_FRAMES;
        dev.k.launch1(
            "logmel_out",
            total,
            &[
                Arg::P(self.mel.ptr()),
                Arg::P(self.lens.ptr()),
                Arg::P(self.max.ptr()),
                Arg::P(self.out.ptr()),
                long(total),
                int(self.n_mels)?,
            ],
        )
    }
}
