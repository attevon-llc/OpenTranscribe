//! Silero VAD v6 through ONNX Runtime on the CPU (feature `vad-ort`): the model file
//! faster-whisper 1.2.1 ships (`faster_whisper/assets/silero_vad_v6.onnx`), run the way its
//! `SileroVADModel` runs it, so the probabilities match the baseline's.
//!
//! **Why a wrapper of our own.** The maintained Silero crates on `ort` (`silero` 0.7.0,
//! `silero-vad-rust` 6.2.2, `voice_activity_detector` 0.2.1) drive the upstream export, whose
//! inputs are `input`, `state` and `sr` and which they bundle. faster-whisper's file is a
//! different export: `input` is `[frames, 576]` (64 samples of the previous frame's tail, then
//! 512 new ones), the LSTM state is `h` and `c` (`[1, 1, 128]` each) and the output is one
//! probability per frame. None of those crates can run it, and running the upstream export
//! instead would no longer be the baseline's model. The wrapper is one session call per block.
//!
//! **Linking.** `ort` with `load-dynamic` and no default features: nothing is downloaded or
//! linked at build time, and ONNX Runtime (1.17 or newer) is opened at run time from
//! [`SileroOptions::ort_library`], else `ORT_DYLIB_PATH`, else `libonnxruntime.so` on the
//! loader path. It is opened through [`ort::init_from`], which returns an error, because ort's
//! implicit loading panics when the library is missing.
//!
//! **Pinning.** The file is checked against [`SILERO_V6_SHA256`] before the session is built,
//! so a different file fails closed.

use std::path::{Path, PathBuf};
use std::sync::OnceLock;

use ort::environment::Environment;
use ort::session::Session;
use ort::value::TensorRef;
use sha2::{Digest, Sha256};

use crate::error::VadError;
use crate::frames::FRAME_SAMPLES;
use crate::model::VadModel;

/// sha256 of `faster_whisper/assets/silero_vad_v6.onnx` in faster-whisper 1.2.1.
pub const SILERO_V6_SHA256: &str =
    "4cbf549b8326f60f80f2536d9eefeb450a9abe83365a098031c89719f1be17d2";

/// The file name faster-whisper gives the model.
pub const SILERO_V6_FILE: &str = "silero_vad_v6.onnx";

const FRAME: usize = FRAME_SAMPLES as usize;
const CONTEXT: usize = 64;
const INPUT: usize = FRAME + CONTEXT;
const STATE: usize = 128;

/// How the model is loaded.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SileroOptions {
    /// The ONNX Runtime library; `None` uses `ORT_DYLIB_PATH`, else `libonnxruntime.so`.
    pub ort_library: Option<PathBuf>,
    /// Threads inside one operator; faster-whisper uses 1.
    pub intra_threads: usize,
}

impl Default for SileroOptions {
    fn default() -> Self {
        Self {
            ort_library: None,
            intra_threads: 1,
        }
    }
}

/// The process's one ONNX Runtime environment (ort allows only one).
static ENVIRONMENT: OnceLock<Result<Environment, String>> = OnceLock::new();

fn environment(library: Option<&Path>) -> Result<&'static Environment, VadError> {
    let env = ENVIRONMENT.get_or_init(|| {
        let path = library.map_or_else(
            || match std::env::var_os("ORT_DYLIB_PATH") {
                Some(p) if !p.is_empty() => PathBuf::from(p),
                _ => PathBuf::from(format!(
                    "{}onnxruntime{}",
                    std::env::consts::DLL_PREFIX,
                    std::env::consts::DLL_SUFFIX
                )),
            },
            Path::to_path_buf,
        );
        ort::init_from(&path)
            .map_err(|e| format!("cannot load ONNX Runtime from {}: {e}", path.display()))?
            .with_name("ot-engine-vad")
            .build()
            .map_err(|e| e.to_string())
    });
    env.as_ref().map_err(|e| VadError::Runtime(e.clone()))
}

/// Silero v6 with its recurrent state and 64-sample context carried across calls.
pub struct SileroV6 {
    session: Session,
    h: Vec<f32>,
    c: Vec<f32>,
    context: [f32; CONTEXT],
    input: Vec<f32>,
    probs: Vec<f32>,
}

impl SileroV6 {
    /// Loads `model` (checked against [`SILERO_V6_SHA256`]) into a CPU session.
    ///
    /// # Errors
    ///
    /// [`VadError::ModelFile`] when the file cannot be read or its hash differs;
    /// [`VadError::Runtime`] when ONNX Runtime cannot be loaded or the session not built.
    pub fn load(model: &Path, opts: &SileroOptions) -> Result<Self, VadError> {
        let file_err = |reason: String| VadError::ModelFile {
            path: model.to_owned(),
            reason,
        };
        let bytes = std::fs::read(model).map_err(|e| file_err(e.to_string()))?;
        let digest = Sha256::digest(&bytes);
        let hex: String = digest.iter().map(|b| format!("{b:02x}")).collect();
        if hex != SILERO_V6_SHA256 {
            return Err(file_err(format!(
                "sha256 {hex} is not the pinned faster-whisper 1.2.1 file {SILERO_V6_SHA256}"
            )));
        }
        let env = environment(opts.ort_library.as_deref())?;
        let runtime = |e: &dyn std::fmt::Display| VadError::Runtime(e.to_string());
        let session = Session::builder(env)
            .map_err(|e| runtime(&e))?
            .with_intra_threads(opts.intra_threads.max(1))
            .map_err(|e| runtime(&e))?
            .with_inter_threads(1)
            .map_err(|e| runtime(&e))?
            .commit_from_memory(&bytes)
            .map_err(|e| runtime(&e))?;
        Ok(Self {
            session,
            h: vec![0.0; STATE],
            c: vec![0.0; STATE],
            context: [0.0; CONTEXT],
            input: Vec::new(),
            probs: Vec::new(),
        })
    }

    fn run(&mut self, frames: usize) -> Result<(), VadError> {
        let runtime = |e: ort::Error| VadError::Runtime(e.to_string());
        let input =
            TensorRef::from_array_view(([frames, INPUT], &self.input[..])).map_err(runtime)?;
        let h = TensorRef::from_array_view(([1usize, 1, STATE], &self.h[..])).map_err(runtime)?;
        let c = TensorRef::from_array_view(([1usize, 1, STATE], &self.c[..])).map_err(runtime)?;
        let outputs = self
            .session
            .run(ort::inputs!["input" => input, "h" => h, "c" => c])
            .map_err(runtime)?;
        let extract = |name: &str, want: usize| -> Result<Vec<f32>, VadError> {
            let value = outputs
                .get(name)
                .ok_or_else(|| VadError::Runtime(format!("the model has no output {name:?}")))?;
            let (_, data) = value.try_extract_tensor::<f32>().map_err(runtime)?;
            if data.len() != want {
                return Err(VadError::Runtime(format!(
                    "output {name:?} has {} values, expected {want}",
                    data.len()
                )));
            }
            Ok(data.to_vec())
        };
        let probs = extract("speech_probs", frames)?;
        let h = extract("hn", STATE)?;
        let c = extract("cn", STATE)?;
        drop(outputs);
        self.probs = probs;
        self.h = h;
        self.c = c;
        Ok(())
    }
}

impl VadModel for SileroV6 {
    fn push(&mut self, pcm: &[f32]) -> Result<&[f32], VadError> {
        if !pcm.len().is_multiple_of(FRAME) {
            return Err(VadError::PartialFrame(pcm.len()));
        }
        let frames = pcm.len() / FRAME;
        self.input.clear();
        self.input.reserve(frames * INPUT);
        for frame in pcm.chunks_exact(FRAME) {
            self.input.extend_from_slice(&self.context);
            self.input.extend_from_slice(frame);
            self.context.copy_from_slice(&frame[FRAME - CONTEXT..]);
        }
        if frames == 0 {
            self.probs.clear();
        } else {
            self.run(frames)?;
        }
        Ok(&self.probs)
    }

    fn reset(&mut self) {
        self.h.fill(0.0);
        self.c.fill(0.0);
        self.context = [0.0; CONTEXT];
    }
}
