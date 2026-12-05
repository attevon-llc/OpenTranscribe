//! faster-whisper's VAD windows, as `py/fw_windows.py dump` writes them
//!
//! Both engines must decode identical windows (survey §8), so the native pipeline does not
//! run its own VAD in the spike: it reads the windows faster-whisper 1.2.1's
//! `BatchedInferencePipeline` builds (Silero VAD, then `collect_chunks` to at most 30 s, the
//! speech of a window concatenated) and maps word times back to the file with a port of
//! `SpeechTimestampsMap` (`faster_whisper/vad.py`).

use std::path::Path;

use serde::Deserialize;

use crate::error::{Error, Result, read_json};
use crate::words::{FRAMES_PER_SECOND, Word, np_round2};

/// A speech chunk from Silero VAD, in samples
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
pub struct SpeechChunk {
    /// First sample
    pub start: usize,
    /// One past the last sample
    pub end: usize,
}

/// One window: up to 30 s of speech, concatenated from `ranges`
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Window {
    /// Seconds of speech before this window (`chunk_metadata["offset"]`)
    pub offset: f64,
    /// Seconds of audio in the window
    pub duration: f64,
    /// `[start, end)` sample ranges of the file, concatenated in order
    pub ranges: Vec<[usize; 2]>,
}

impl Window {
    /// `seek`: the window start in mel frames, `int(offset * 100)`
    pub fn seek(&self) -> i64 {
        (self.offset * FRAMES_PER_SECOND) as i64
    }

    /// The `num_frames` the alignment pass crops to: `int(ceil(duration) * 100)`
    pub fn num_frames(&self) -> usize {
        self.duration.ceil() as usize * FRAMES_PER_SECOND as usize
    }

    /// Samples in the window
    pub fn samples(&self) -> usize {
        self.ranges.iter().map(|[a, b]| b - a).sum()
    }

    /// The window's audio from the file's
    ///
    /// # Errors
    ///
    /// When a range lies outside the audio
    pub fn audio(&self, file: &[f32]) -> Result<Vec<f32>> {
        let mut out = Vec::with_capacity(self.samples());
        for &[a, b] in &self.ranges {
            out.extend_from_slice(file.get(a..b).ok_or_else(|| {
                Error::invalid(format!(
                    "window range {a}..{b} outside {} samples",
                    file.len()
                ))
            })?);
        }
        Ok(out)
    }
}

/// `windows.json`
#[derive(Debug, Clone, Deserialize)]
pub struct WindowFile {
    /// The audio the windows were cut from
    pub source: String,
    /// Samples of `audio.f32`
    pub samples: usize,
    /// Always 16000
    pub sample_rate: usize,
    /// Silero's speech chunks, for mapping times back to the file
    pub speech_chunks: Vec<SpeechChunk>,
    /// The windows, in order
    pub windows: Vec<Window>,
}

impl WindowFile {
    /// Reads `dir/windows.json` and `dir/audio.f32`
    ///
    /// # Errors
    ///
    /// When either file is missing or they disagree on the sample count
    pub fn load(dir: &Path) -> Result<(Self, Vec<f32>)> {
        let doc: Self = read_json(&dir.join("windows.json"))?;
        let p = dir.join("audio.f32");
        let bytes = std::fs::read(&p).map_err(|e| Error::io(&p, e))?;
        let (chunks, rest) = bytes.as_chunks::<4>();
        if !rest.is_empty() || chunks.len() != doc.samples || doc.sample_rate != 16_000 {
            return Err(Error::invalid(format!(
                "{}: {} bytes for {} samples at {} Hz",
                p.display(),
                bytes.len(),
                doc.samples,
                doc.sample_rate
            )));
        }
        let audio = chunks.iter().map(|&c| f32::from_le_bytes(c)).collect();
        Ok((doc, audio))
    }
}

/// `SpeechTimestampsMap`: times on the speech-only timeline back to the file's
#[derive(Debug, Clone)]
pub struct SpeechTimestampsMap {
    chunk_end_sample: Vec<i64>,
    total_silence_before: Vec<f64>,
}

impl SpeechTimestampsMap {
    /// From Silero's speech chunks
    pub fn new(chunks: &[SpeechChunk]) -> Self {
        let (mut previous_end, mut silent) = (0i64, 0i64);
        let (mut ends, mut before) = (vec![], vec![]);
        for c in chunks {
            silent += c.start as i64 - previous_end;
            previous_end = c.end as i64;
            ends.push(c.end as i64 - silent);
            before.push(silent as f64 / 16_000.0);
        }
        Self {
            chunk_end_sample: ends,
            total_silence_before: before,
        }
    }

    /// `get_chunk_index`
    pub fn chunk_index(&self, time: f64, is_end: bool) -> usize {
        let sample = (time * 16_000.0) as i64;
        if is_end && let Some(i) = self.chunk_end_sample.iter().position(|&e| e == sample) {
            return i;
        }
        let bisect = self.chunk_end_sample.partition_point(|&e| e <= sample);
        bisect.min(self.chunk_end_sample.len().saturating_sub(1))
    }

    /// `get_original_time` with numpy rounding, as words carry `np.float64` times
    pub fn original_time(&self, time: f64, chunk_index: usize) -> f64 {
        let before = self
            .total_silence_before
            .get(chunk_index)
            .copied()
            .unwrap_or(0.0);
        np_round2(before + time)
    }

    /// `restore_speech_timestamps` for one segment's words: each word maps through the chunk
    /// holding its midpoint
    pub fn restore_words(&self, words: &mut [Word]) {
        for w in words {
            let k = self.chunk_index((w.start + w.end) / 2.0, false);
            w.start = self.original_time(w.start, k);
            w.end = self.original_time(w.end, k);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[derive(Deserialize)]
    struct Restore {
        time: f64,
        is_end: bool,
        index: usize,
        original: f64,
    }

    #[derive(Deserialize)]
    struct Case {
        samples: usize,
        speech_chunks: Vec<SpeechChunk>,
        windows: Vec<Window>,
        restore: Vec<Restore>,
    }

    fn fixture() -> Vec<Case> {
        let p = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/windows.json");
        read_json(&p).expect("tests/fixtures/windows.json")
    }

    #[test]
    fn windows_cover_what_collect_chunks_concatenates() {
        for (k, c) in fixture().iter().enumerate() {
            let file: Vec<f32> = (0..c.samples).map(|i| i as f32).collect();
            for w in &c.windows {
                let a = w.audio(&file).expect("in range");
                assert_eq!(a.len(), w.samples());
                assert!(
                    (w.duration - a.len() as f64 / 16_000.0).abs() < 1e-9,
                    "case {k}"
                );
            }
        }
    }

    #[test]
    fn restore_matches_speech_timestamps_map() {
        for (k, c) in fixture().iter().enumerate() {
            let m = SpeechTimestampsMap::new(&c.speech_chunks);
            for r in &c.restore {
                let i = m.chunk_index(r.time, r.is_end);
                assert_eq!(i, r.index, "case {k} time {}", r.time);
                assert_eq!(
                    m.original_time(r.time, i),
                    r.original,
                    "case {k} time {}",
                    r.time
                );
            }
        }
    }

    #[test]
    fn loads_a_dump_in_fw_windows_format() {
        // the key set `py/fw_windows.py dump` writes, VadOptions included (ignored here)
        let dir = tempfile::tempdir().expect("tempdir");
        let doc = r#"{"source": "a.wav", "samples": 4, "sample_rate": 16000,
            "vad": {"threshold": 0.5, "max_speech_duration_s": 30},
            "speech_chunks": [{"start": 1, "end": 3}],
            "windows": [{"offset": 0.0, "duration": 0.000125, "ranges": [[1, 3]]}]}"#;
        std::fs::write(dir.path().join("windows.json"), doc).expect("write");
        let audio: Vec<u8> = [0.5f32, 1.0, 2.0, 3.0]
            .iter()
            .flat_map(|v| v.to_le_bytes())
            .collect();
        std::fs::write(dir.path().join("audio.f32"), &audio).expect("write");
        let (f, a) = WindowFile::load(dir.path()).expect("load");
        assert_eq!(f.windows[0].audio(&a).expect("audio"), vec![1.0, 2.0]);
        std::fs::write(dir.path().join("audio.f32"), &audio[..12]).expect("write");
        assert!(
            WindowFile::load(dir.path()).is_err(),
            "sample count mismatch"
        );
    }

    #[test]
    fn seek_and_num_frames() {
        let w = Window {
            offset: 12.345_678,
            duration: 29.01,
            ranges: vec![],
        };
        assert_eq!(w.seek(), 1234);
        assert_eq!(w.num_frames(), 3000);
    }
}
