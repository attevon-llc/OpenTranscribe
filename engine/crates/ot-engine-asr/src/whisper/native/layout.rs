//! A job's windows on the speech timeline and the file they were cut from.
//!
//! A job submitted whole knows all of it at once. A job opened while the VAD scan still plans
//! it ([`crate::backend::AsrBackend::open`]) grows window by window, and learns the file's
//! length when it is sealed. A window decodes with only its own place (its duration), but its
//! words reach the file's timeline through every speech chunk of the file and the file's
//! length (`segments`), so that last step waits for the seal (`deliver`).

use crate::types::WindowSpec;
use crate::whisper::plan::speech_place;

/// What a job's windows share about the timeline.
#[derive(Debug, Default)]
pub struct Layout {
    /// Each window's `(offset, duration)` on the speech timeline, seconds.
    windows: Vec<(f64, f64)>,
    /// Every speech chunk of the windows so far, `[start, end)` samples, in order.
    chunks: Vec<[u64; 2]>,
    /// Samples of speech in the windows so far.
    speech_samples: u64,
    /// Duration of the file, seconds; known once the job is sealed.
    audio_len_s: Option<f64>,
}

impl Layout {
    /// The layout of a job whose windows are all known, in a file of `audio_len_s` seconds.
    #[must_use]
    pub fn whole(windows: &[WindowSpec], audio_len_s: f64) -> Self {
        let mut layout = Self::default();
        layout.extend(windows);
        layout.seal(audio_len_s);
        layout
    }

    /// Appends `windows`, the next ones in index order. Each offset is the speech before the
    /// window, counted in samples, so a layout grown window by window equals the whole one bit
    /// for bit ([`speech_place`]).
    pub fn extend(&mut self, windows: &[WindowSpec]) {
        for w in windows {
            let samples = w.samples();
            self.windows
                .push(speech_place(self.speech_samples, samples));
            self.speech_samples += samples;
            self.chunks.extend(w.spans.iter().map(|s| [s.start, s.end]));
        }
    }

    /// The file is complete and `audio_len_s` seconds long; no window follows.
    pub fn seal(&mut self, audio_len_s: f64) {
        self.audio_len_s = Some(audio_len_s);
    }

    /// Windows laid out so far.
    #[must_use]
    pub fn len(&self) -> usize {
        self.windows.len()
    }

    /// Whether no window is laid out yet.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.windows.is_empty()
    }

    /// Window `index`'s `(offset, duration)`, or zeros for a window it does not hold.
    #[must_use]
    pub fn window(&self, index: u32) -> (f64, f64) {
        self.windows
            .get(index as usize)
            .copied()
            .unwrap_or_default()
    }

    /// Every speech chunk and the file's length, once sealed.
    #[must_use]
    pub fn sealed(&self) -> Option<(&[[u64; 2]], f64)> {
        self.audio_len_s.map(|len| (self.chunks.as_slice(), len))
    }

    /// The index of the job's last window once sealed; `u32::MAX` (no window) while open.
    #[must_use]
    pub fn last_index(&self) -> u32 {
        if self.audio_len_s.is_none() {
            return u32::MAX;
        }
        u32::try_from(self.windows.len().saturating_sub(1)).unwrap_or(u32::MAX)
    }

    /// A sealed layout of windows placed by hand, for the executor's tests.
    #[cfg(test)]
    pub(super) fn placed(windows: Vec<(f64, f64)>, audio_len_s: f64) -> Self {
        Self {
            windows,
            audio_len_s: Some(audio_len_s),
            ..Self::default()
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::whisper::plan::speech_offsets;

    fn window(index: u32, spans: &[(u64, u64)]) -> WindowSpec {
        WindowSpec {
            index,
            spans: spans.iter().map(|&(a, b)| a..b).collect(),
        }
    }

    #[test]
    fn a_layout_grown_window_by_window_equals_the_whole_one() {
        let windows = [
            window(0, &[(3, 16_003), (20_000, 33_333)]),
            window(1, &[(40_000, 470_001)]),
            window(2, &[(500_000, 500_007), (600_000, 777_777)]),
        ];
        let whole = Layout::whole(&windows, 50.0);
        let mut grown = Layout::default();
        assert_eq!(grown.last_index(), u32::MAX, "open: no last window yet");
        assert!(grown.sealed().is_none());
        grown.extend(&windows[..1]);
        grown.extend(&windows[1..2]);
        assert_eq!(grown.last_index(), u32::MAX);
        grown.extend(&windows[2..]);
        grown.seal(50.0);
        assert_eq!(grown.windows, whole.windows);
        assert_eq!(grown.windows, speech_offsets(&windows));
        assert_eq!(grown.sealed(), whole.sealed());
        assert_eq!(grown.last_index(), 2);
        assert_eq!(grown.window(1), whole.window(1));
        assert_eq!(grown.window(9), (0.0, 0.0));
    }
}
