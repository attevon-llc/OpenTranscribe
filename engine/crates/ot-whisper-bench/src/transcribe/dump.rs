//! The whole-file window dump `oracle_real_faster_whisper.py hyp` writes beside its hypotheses
//! (`<out>/windows/<recording>/`): the decoded audio as s16 PCM and `windows.json`
//! (`ot-wn-file-windows/v1`), the windows faster-whisper's batched pipeline decoded and the prompt
//! and suppression ids it decoded them with. `transcribe` decodes exactly these.

use std::path::{Path, PathBuf};

use ot_whisper::mel::{PadMode, SAMPLE_RATE, WINDOW_SAMPLES};
use ot_whisper::reference::mel::log_mel;
use serde::Deserialize;

/// The schema name of `windows.json`.
pub const WINDOWS_SCHEMA: &str = "ot-wn-file-windows/v1";

/// The file name of the window list in a recording's dump directory.
pub const WINDOWS_FILE: &str = "windows.json";

/// A dump that cannot be read or does not describe decodable windows.
#[derive(Debug, thiserror::Error)]
pub enum DumpError {
    /// A file could not be read or parsed.
    #[error("{path}: {reason}")]
    Input {
        /// The file.
        path: PathBuf,
        /// What went wrong.
        reason: String,
    },
    /// The document parsed but is not a usable dump.
    #[error("{path}: {reason}")]
    Invalid {
        /// The file.
        path: PathBuf,
        /// What is wrong.
        reason: String,
    },
}

/// One window: the source sample ranges whose concatenation is its audio.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Window {
    /// Start of the window in seconds, as faster-whisper's `collect_chunks` reports it.
    pub offset: f64,
    /// Seconds of speech in the window.
    pub duration: f64,
    /// `[start, end)` sample ranges of the decoded audio, in order.
    pub ranges: Vec<[u64; 2]>,
}

impl Window {
    /// The span of source time the window covers, in seconds: the first range's start to the last
    /// range's end.
    #[must_use]
    pub fn span_s(&self) -> (f64, f64) {
        let rate = f64::from(SAMPLE_RATE);
        let start = self
            .ranges
            .first()
            .map_or(self.offset, |r| r[0] as f64 / rate);
        let end = self
            .ranges
            .last()
            .map_or(self.offset, |r| r[1] as f64 / rate);
        (start, end)
    }

    fn samples(&self) -> u64 {
        self.ranges.iter().map(|[a, b]| b.saturating_sub(*a)).sum()
    }
}

/// `windows.json`.
#[derive(Debug, Clone, Deserialize)]
pub struct FileWindows {
    /// `ot-wn-file-windows/v1`.
    pub schema: String,
    /// Recording id, the hypothesis file's name.
    pub recording_id: String,
    /// sha256 of the source audio file, when the corpus manifest names one.
    pub audio_sha256: Option<String>,
    /// Sample rate of the PCM; must be 16 kHz.
    pub sample_rate: u32,
    /// Samples in the PCM file.
    pub samples: u64,
    /// The PCM file name, relative to the dump directory.
    pub pcm: String,
    /// Prompt token ids, `<|startoftranscript|>` to `<|notimestamps|>`.
    pub prompt: Vec<u32>,
    /// faster-whisper's resolved suppression list (`get_suppressed_tokens(tokenizer, [-1])`).
    pub suppress_tokens: Vec<u32>,
    /// Whether a blank and `<|endoftext|>` are suppressed at the first step.
    pub suppress_blank: bool,
    /// The windows, in decode order.
    pub windows: Vec<Window>,
}

/// One recording's dump: its window list and PCM.
#[derive(Debug, Clone)]
pub struct Dump {
    /// The window list.
    pub doc: FileWindows,
    /// The decoded audio.
    pub pcm: Vec<i16>,
}

fn input(path: &Path, reason: impl std::fmt::Display) -> DumpError {
    DumpError::Input {
        path: path.to_owned(),
        reason: reason.to_string(),
    }
}

fn invalid(path: &Path, reason: impl Into<String>) -> DumpError {
    DumpError::Invalid {
        path: path.to_owned(),
        reason: reason.into(),
    }
}

impl FileWindows {
    /// Checks what the decode relies on: the schema, 16 kHz, a prompt, and windows of at most
    /// 30 s whose ranges are ordered and inside the PCM.
    ///
    /// # Errors
    ///
    /// [`DumpError::Invalid`] naming the first problem.
    pub fn validate(&self, path: &Path) -> Result<(), DumpError> {
        if self.schema != WINDOWS_SCHEMA {
            return Err(invalid(
                path,
                format!("schema: expected {WINDOWS_SCHEMA:?}, got {:?}", self.schema),
            ));
        }
        if self.sample_rate != SAMPLE_RATE {
            return Err(invalid(
                path,
                format!("sample_rate {} is not 16000", self.sample_rate),
            ));
        }
        if self.prompt.is_empty() {
            return Err(invalid(path, "the prompt is empty"));
        }
        for (i, w) in self.windows.iter().enumerate() {
            let mut previous = 0;
            for [a, b] in &w.ranges {
                if a >= b || *a < previous || *b > self.samples {
                    return Err(invalid(
                        path,
                        format!(
                            "window {i}: range [{a}, {b}) is empty, out of order or past the audio"
                        ),
                    ));
                }
                previous = *b;
            }
            if w.ranges.is_empty() || w.samples() > WINDOW_SAMPLES as u64 {
                return Err(invalid(
                    path,
                    format!(
                        "window {i}: {} samples, need 1..={WINDOW_SAMPLES}",
                        w.samples()
                    ),
                ));
            }
        }
        Ok(())
    }
}

/// Reads and checks the dump in `dir`.
///
/// # Errors
///
/// [`DumpError`] for a missing or malformed file, or a PCM whose length is not `samples`.
pub fn read(dir: &Path) -> Result<Dump, DumpError> {
    let path = dir.join(WINDOWS_FILE);
    let text = std::fs::read_to_string(&path).map_err(|e| input(&path, e))?;
    let doc: FileWindows = serde_json::from_str(&text).map_err(|e| input(&path, e))?;
    doc.validate(&path)?;
    let pcm_path = dir.join(&doc.pcm);
    let bytes = std::fs::read(&pcm_path).map_err(|e| input(&pcm_path, e))?;
    if bytes.len() as u64 != doc.samples * 2 {
        return Err(invalid(
            &pcm_path,
            format!(
                "{} bytes, expected {} s16 samples",
                bytes.len(),
                doc.samples
            ),
        ));
    }
    let pcm = bytes
        .chunks_exact(2)
        .map(|b| i16::from_le_bytes([b[0], b[1]]))
        .collect();
    Ok(Dump { doc, pcm })
}

impl Dump {
    /// A window's audio: the concatenation of its ranges.
    #[must_use]
    pub fn window_pcm(&self, window: &Window) -> Vec<i16> {
        window
            .ranges
            .iter()
            .flat_map(|[a, b]| {
                let (a, b) = (
                    usize::try_from(*a).unwrap_or(0),
                    usize::try_from(*b).unwrap_or(0),
                );
                self.pcm.get(a..b).unwrap_or(&[]).iter().copied()
            })
            .collect()
    }

    /// Log-mel features `[n_mels][3000]` of every window, in faster-whisper's padding mode
    /// (the f64 host reference, rounded to `f32` for the model).
    ///
    /// # Errors
    ///
    /// The front end refused a window or the mel bin count.
    pub fn features(&self, n_mels: usize) -> Result<Vec<Vec<f32>>, ot_whisper::mel::MelError> {
        self.doc
            .windows
            .iter()
            .map(|w| {
                let mel = log_mel(&self.window_pcm(w), n_mels, PadMode::FeaturesZero)?;
                Ok(mel.into_iter().map(|v| v as f32).collect())
            })
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn doc(windows: Vec<Window>) -> FileWindows {
        FileWindows {
            schema: WINDOWS_SCHEMA.to_owned(),
            recording_id: "r".to_owned(),
            audio_sha256: None,
            sample_rate: 16_000,
            samples: 1_000_000,
            pcm: "audio.s16".to_owned(),
            prompt: vec![1, 2],
            suppress_tokens: vec![],
            suppress_blank: true,
            windows,
        }
    }

    fn window(ranges: &[[u64; 2]]) -> Window {
        Window {
            offset: 0.0,
            duration: 0.0,
            ranges: ranges.to_vec(),
        }
    }

    #[test]
    fn a_window_spans_its_first_start_to_its_last_end() {
        let w = window(&[[16_000, 32_000], [48_000, 80_000]]);
        assert_eq!(w.span_s(), (1.0, 5.0));
    }

    #[test]
    fn ordered_ranges_inside_the_audio_are_accepted() {
        let d = doc(vec![window(&[[0, 10], [20, 30]]), window(&[[40, 480_040]])]);
        assert!(d.validate(Path::new("w.json")).is_ok());
    }

    #[test]
    fn bad_windows_are_refused() {
        let p = Path::new("w.json");
        for ranges in [
            vec![[10, 10]],             // empty
            vec![[20, 30], [0, 10]],    // out of order
            vec![[999_990, 1_000_001]], // past the audio
            vec![[0, 480_001]],         // longer than 30 s
            vec![],                     // no audio at all
        ] {
            assert!(
                doc(vec![window(&ranges)]).validate(p).is_err(),
                "{ranges:?}"
            );
        }
        let mut wrong = doc(vec![]);
        wrong.schema = "ot-parity-hyp/v1".to_owned();
        assert!(wrong.validate(p).is_err());
        let mut no_prompt = doc(vec![]);
        no_prompt.prompt.clear();
        assert!(no_prompt.validate(p).is_err());
    }

    #[test]
    fn a_window_is_the_concatenation_of_its_ranges() {
        let dump = Dump {
            doc: doc(vec![]),
            pcm: (0..10).collect(),
        };
        assert_eq!(
            dump.window_pcm(&window(&[[1, 3], [6, 8]])),
            vec![1, 2, 6, 7]
        );
    }
}
