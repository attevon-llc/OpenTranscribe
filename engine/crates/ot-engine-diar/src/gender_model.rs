//! The production [`GenderClassifier`]: the pinned wav2vec2 gender model
//! (`prithivMLmods/Common-Voice-Gender-Detection`, model set `gender`) on `ot-encoder`.
//!
//! The model directory is the set as published (`model.safetensors`, `config.json`,
//! `preprocessor_config.json`); `ot-encoder`'s exporter reads it in memory at load, so nothing is
//! converted on disk. Two backends implement [`AudioBackend`] with the same contract:
//!
//! - [`GenderDevice::Cpu`]: the native CPU backend ([`ot_encoder::cpu::Cpu`]), FP32 weights on
//!   `f32` products across a bounded thread pool (the lite image and any CPU deployment);
//! - [`GenderDevice::Cuda`]: [`DeviceWav2vec2`], FP16 storage and FP32 accumulation on the `nn`
//!   kernels (needs the `kernels` feature's embedded artifacts and an sm_80 card for the fused
//!   attention).
//!
//! Both apply the checkpoint's `do_normalize` (`(x - mean) / sqrt(var + 1e-7)` over the clip)
//! and the head's softmax; this type maps the head's columns onto `LABELS` by name, so a
//! checkpoint whose `id2label` is ordered differently still answers `[female, male]`.

use std::path::Path;
use std::sync::Arc;

use ot_encoder::audio::{AudioBatch, MAX_CLIP_SECONDS};
use ot_encoder::cpu::{Compute, Cpu};
use ot_encoder::export::{ExportOptions, describe_encoder, export_encoder};
use ot_encoder::families::wav2vec2::{self, DeviceWav2vec2};
use ot_encoder::head::{Activation, Head};
use ot_encoder::manifest::WeightDtype;
use ot_encoder::{AudioBackend, EncoderError, Output};

use crate::gender::{
    GenderClassifier, GenderError, GenderPolicy, LABELS, Probabilities, SAMPLE_RATE, SpeakerGender,
};

/// Where the gender model runs.
#[derive(Debug, Clone)]
pub enum GenderDevice {
    /// The native CPU backend, FP32, on `compute`: the engine's one CPU pool, which the server
    /// built from the `[cpu]` budget.
    Cpu {
        /// The pool the model computes on.
        compute: Arc<Compute>,
    },
    /// The CUDA path on visible device `ordinal`.
    Cuda {
        /// The visible device (`CUDA_VISIBLE_DEVICES` decides which host card it is).
        ordinal: usize,
    },
}

/// Where the weights came from, recorded in the exported manifest.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GenderProvenance {
    /// Hugging Face repository of the set.
    pub repository: String,
    /// Pinned revision.
    pub revision: String,
    /// SPDX licence id.
    pub license: String,
}

/// Device bytes the set in `dir` takes on a card, from its JSON files alone (the weights are not
/// read): what the engine leases for the model before it loads it
/// ([`leased_bytes`](ot_encoder::families::wav2vec2::leased_bytes): the FP16 weights, the scratch
/// of the longest clip and the libraries' own memory; the CUDA context is not in it).
///
/// # Errors
///
/// [`GenderError::Config`] for a set whose files cannot be read or describe no wav2vec2 model.
pub fn leased_bytes(dir: &Path, provenance: &GenderProvenance) -> Result<u64, GenderError> {
    let options = ExportOptions {
        dtype: WeightDtype::F16,
        repository: Some(provenance.repository.clone()),
        revision: Some(provenance.revision.clone()),
        license: provenance.license.clone(),
    };
    let model = |e: &dyn std::fmt::Display| config(format!("gender model {}: {e}", dir.display()));
    let manifest = describe_encoder(dir, &options).map_err(|e| model(&e))?;
    wav2vec2::leased_bytes(&manifest).map_err(|e| model(&e))
}

/// The wav2vec2 gender classifier over one [`AudioBackend`].
pub struct Wav2vec2Gender {
    backend: Box<dyn AudioBackend>,
    /// The head's column of each of [`LABELS`].
    columns: [usize; 2],
}

impl std::fmt::Debug for Wav2vec2Gender {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Wav2vec2Gender")
            .field("columns", &self.columns)
            .finish_non_exhaustive()
    }
}

fn config(message: impl Into<String>) -> GenderError {
    GenderError::Config(message.into())
}

/// A failed pass: the device's own failures abort, anything about the clip skips it.
fn pass_error(e: EncoderError) -> GenderError {
    match e {
        EncoderError::Device(m) => GenderError::DeviceFault(m),
        other => GenderError::Inference(other.to_string()),
    }
}

impl Wav2vec2Gender {
    /// The classifier over `backend`, which must hold a two-label softmax audio classifier at
    /// 16 kHz whose labels are `female` and `male` in any order.
    ///
    /// # Errors
    ///
    /// [`GenderError::Config`] naming what the model lacks.
    pub(crate) fn new(backend: Box<dyn AudioBackend>) -> Result<Self, GenderError> {
        let manifest = backend.manifest();
        let audio = manifest
            .audio
            .as_ref()
            .ok_or_else(|| config("the gender model is not an audio model"))?;
        if f64::from(audio.sampling_rate) != SAMPLE_RATE {
            return Err(config(format!(
                "the gender model takes {} Hz, the engine holds {SAMPLE_RATE} Hz",
                audio.sampling_rate
            )));
        }
        let Head::MeanClassify {
            labels, activation, ..
        } = &manifest.head
        else {
            return Err(config("the gender model has no classification head"));
        };
        if *activation != Activation::Softmax || labels.len() != LABELS.len() {
            return Err(config(format!(
                "the gender model must end in a softmax over {LABELS:?}, not {activation:?} over \
                 {labels:?}"
            )));
        }
        let column = |name: &str| {
            labels.iter().position(|l| l == name).ok_or_else(|| {
                config(format!(
                    "the gender model's labels are {labels:?}, not {LABELS:?}"
                ))
            })
        };
        let columns = [column(LABELS[0])?, column(LABELS[1])?];
        Ok(Self { backend, columns })
    }

    /// Exports the set in `dir` in memory and loads it on `device`.
    ///
    /// # Errors
    ///
    /// [`GenderError::Config`] for a set that cannot be read or is not the gender model, and
    /// [`GenderError::DeviceFault`] when the device or its kernels cannot be loaded.
    pub fn load(
        dir: &Path,
        provenance: &GenderProvenance,
        device: GenderDevice,
    ) -> Result<Self, GenderError> {
        let options = ExportOptions {
            dtype: match &device {
                GenderDevice::Cpu { .. } => WeightDtype::F32,
                GenderDevice::Cuda { .. } => WeightDtype::F16,
            },
            repository: Some(provenance.repository.clone()),
            revision: Some(provenance.revision.clone()),
            license: provenance.license.clone(),
        };
        let exported = export_encoder(dir, &options)
            .map_err(|e| config(format!("gender model {}: {e}", dir.display())))?;
        let backend: Box<dyn AudioBackend> = match device {
            GenderDevice::Cpu { compute } => Box::new(
                Cpu::new(compute)
                    .audio(&exported)
                    .map_err(|e| config(format!("gender model {}: {e}", dir.display())))?,
            ),
            GenderDevice::Cuda { ordinal } => Box::new(
                DeviceWav2vec2::open(ordinal, &exported).map_err(|e| match e {
                    EncoderError::Device(m) => GenderError::DeviceFault(m),
                    other => config(format!("gender model {}: {other}", dir.display())),
                })?,
            ),
        };
        Self::new(backend)
    }

    /// The longest clip the loaded model takes, seconds.
    #[must_use]
    pub(crate) fn max_clip_seconds(&self) -> f64 {
        self.backend.manifest().max_seq_length as f64 / SAMPLE_RATE
    }
}

impl Wav2vec2Gender {
    /// The two probabilities of the output's row `row`, in [`LABELS`] order.
    fn probabilities(&self, scores: &[f32], row: usize) -> Result<Probabilities, GenderError> {
        let [f, m] = self.columns;
        // `new` checked the head has exactly the labels of `LABELS`
        let width = LABELS.len();
        let row = scores.get(row * width..(row + 1) * width).unwrap_or(&[]);
        match (row.get(f), row.get(m)) {
            (Some(&female), Some(&male)) => Ok([female, male]),
            _ => Err(GenderError::Inference(format!(
                "{} scores for one clip",
                row.len()
            ))),
        }
    }

    /// One model call over `clips`: each clip's probabilities, or the error that refused them.
    fn run(&self, clips: &[&[f32]]) -> Result<Vec<Probabilities>, GenderError> {
        let output = self
            .backend
            .run(&AudioBatch::new(clips))
            .map_err(pass_error)?;
        let Output::Scores { scores, .. } = output else {
            return Err(GenderError::Inference(
                "the gender model returned embeddings".into(),
            ));
        };
        (0..clips.len())
            .map(|row| self.probabilities(&scores, row))
            .collect()
    }
}

impl GenderClassifier for Wav2vec2Gender {
    fn classify(&self, clip: &[f32]) -> Result<Probabilities, GenderError> {
        Ok(self.run(&[clip])?[0])
    }

    /// The clips in one call, which the device runs together by length bucket. A call the model
    /// refuses for a reason about the clips is run again one clip at a time, so a bad clip costs
    /// only its own answer; a device fault is every clip's.
    fn classify_many(&self, clips: &[&[f32]]) -> Vec<Result<Probabilities, GenderError>> {
        match self.run(clips) {
            Ok(all) => all.into_iter().map(Ok).collect(),
            Err(GenderError::DeviceFault(m)) => clips
                .iter()
                .map(|_| Err(GenderError::DeviceFault(m.clone())))
                .collect(),
            Err(_) if clips.len() > 1 => clips.iter().map(|clip| self.classify(clip)).collect(),
            Err(e) => vec![Err(e)],
        }
    }
}

/// The gender model in `dir` on `device` under a clip cap of `max_clip_seconds`: what
/// `Wiring.gender` holds.
///
/// # Errors
///
/// [`Wav2vec2Gender::load`]'s, and [`GenderError::Config`] for a cap the policy refuses or
/// longer than the model takes.
pub fn load_speaker_gender(
    dir: &Path,
    provenance: &GenderProvenance,
    device: GenderDevice,
    max_clip_seconds: f64,
) -> Result<SpeakerGender, GenderError> {
    let policy = GenderPolicy::new(max_clip_seconds)?;
    let model = Wav2vec2Gender::load(dir, provenance, device)?;
    if max_clip_seconds > model.max_clip_seconds() {
        return Err(config(format!(
            "max_clip_seconds {max_clip_seconds} exceeds the {} s the gender model takes \
             (ot-encoder's MAX_CLIP_SECONDS is {MAX_CLIP_SECONDS})",
            model.max_clip_seconds()
        )));
    }
    Ok(SpeakerGender::new(Arc::new(model), policy))
}

#[cfg(test)]
#[path = "gender_model_tests.rs"]
mod tests;
