//! Loading the window list and slicing its audio, shared by `s4` and `s4b`.

use std::path::Path;

use spike_common::{Result, SpikeError, wav};
use spike_diar::windows::{Window, WindowList};

/// Read a window list.
pub(crate) fn load(path: &Path) -> Result<WindowList> {
    let bytes = std::fs::read(path).map_err(|source| SpikeError::Io {
        op: "read",
        path: path.to_path_buf(),
        source,
    })?;
    serde_json::from_slice(&bytes).map_err(|source| SpikeError::Json {
        context: path.display().to_string(),
        source,
    })
}

/// Decodes each recording once, however many windows it has: the list is ordered by recording,
/// so only the latest recording stays in memory.
#[derive(Debug, Default)]
pub(crate) struct WindowAudio {
    current: Option<(String, Vec<f32>)>,
}

impl WindowAudio {
    /// The samples of `window`, decoding its recording when it is not the cached one.
    pub(crate) fn samples(&mut self, audio_dir: &Path, window: &Window) -> Result<&[f32]> {
        if self
            .current
            .as_ref()
            .is_none_or(|(wav_path, _)| *wav_path != window.wav)
        {
            let audio = wav::read_mono_16k(&audio_dir.join(&window.wav))?;
            self.current = Some((window.wav.clone(), audio));
        }
        let (_, audio) = self.current.as_ref().ok_or_else(|| {
            SpikeError::Invalid("window audio cache is empty after a load".into())
        })?;
        Ok(wav::slice_seconds(audio, window.start_s, window.end_s))
    }
}
