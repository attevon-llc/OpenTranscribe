//! [`DiarBackend`] over speakrs 0.8.1: one weight copy for diarization and `Embed`.
//!
//! The runner thread owns the models. For one recording it runs the GPU half with
//! `DiarizationPipeline::run_inference_only` on borrowed models and leaves clustering to the CPU
//! pool through `post_inference` (plan F5). For several recordings it uses
//! `run_batch_with_config`, which lets speakrs segment the next file while it embeds the current
//! one (the unit's result is then already finished). `OwnedDiarizationPipeline`, `into_queued`
//! and `run_batch_stream` are not used: they hide the models or hold whole recordings in owned
//! memory (plan F4, F8).

use std::sync::Arc;

use ot_engine_gpu::Lease;
use speakrs::inference::{EmbeddingModel, MaskedEmbeddingInput, SegmentationModel};
use speakrs::pipeline::{
    BatchInput, DiarizationPipeline, DiarizationResult, InferenceArtifacts, PipelineConfig,
    PipelineError, PldaTransform, post_inference,
};

use crate::backend::{DiarBackend, DiarCapabilities, Finisher};
use crate::error::DiarError;
use crate::live::{LocalActivity, MaskedItem, decode_powerset};
use crate::result::{RawCentroid, RawDiarization, RawTurn, map_result};
use crate::types::{DiarInput, DiarOptions, DiarTimings, Diarization, EMBEDDING_DIM, Vector};

/// What `infer` hands to the finisher.
pub struct SpeakrsInference {
    file_id: String,
    stage: Stage,
}

impl std::fmt::Debug for SpeakrsInference {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("SpeakrsInference")
            .field("file_id", &self.file_id)
            .finish_non_exhaustive()
    }
}

enum Stage {
    /// Inference only: clustering is still to do.
    Artifacts(Box<InferenceArtifacts>),
    /// A multi-file unit: speakrs already clustered it.
    Finished(Box<DiarizationResult>),
}

/// The loaded models.
pub struct SpeakrsBackend {
    pub(crate) seg: SegmentationModel,
    pub(crate) emb: EmbeddingModel,
    pub(crate) plda: PldaTransform,
    pub(crate) config: PipelineConfig,
    pub(crate) caps: DiarCapabilities,
    pub(crate) models_dir: std::path::PathBuf,
    /// The ledger leases, released when the models are dropped.
    pub(crate) _leases: Option<Vec<Lease>>,
}

impl std::fmt::Debug for SpeakrsBackend {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("SpeakrsBackend")
            .field("models_dir", &self.models_dir)
            .finish_non_exhaustive()
    }
}

/// Sorts a speakrs failure into what the engine does about it: an allocation failure fails the
/// unit and may be retried; any other driver error marks the context unusable (the process
/// restarts); everything else fails the unit.
pub(crate) fn classify(e: &PipelineError) -> DiarError {
    #[cfg(feature = "cuda-device")]
    if let PipelineError::Inference(speakrs::inference::InferenceError::Cuda(
        speakrs::inference::CudaError::Driver(d),
    )) = e
    {
        use cudakit::cudarc::driver::sys::CUresult;
        return if d.0 == CUresult::CUDA_ERROR_OUT_OF_MEMORY {
            DiarError::OutOfMemory(e.to_string())
        } else {
            DiarError::DeviceFault(e.to_string())
        };
    }
    DiarError::Inference(e.to_string())
}

impl SpeakrsBackend {
    /// Runs the whole pipeline on one recording and returns speakrs' own result, with the
    /// per-chunk segmentations, embeddings and hard clusters the speaker bank stores. The same two
    /// halves the runner runs (`run_inference_only`, then `post_inference`), on the calling
    /// thread; the engine serves requests through the runner, never through this method.
    ///
    /// # Errors
    ///
    /// The classified failure of either half.
    pub fn diarize_full(&mut self, audio: &[f32]) -> Result<DiarizationResult, DiarError> {
        let mut pipeline = DiarizationPipeline::new_with_config(
            &mut self.seg,
            &mut self.emb,
            &self.models_dir,
            self.config.clone(),
        )
        .map_err(|e| classify(&e))?;
        let artifacts = pipeline
            .run_inference_only(audio)
            .map_err(|e| classify(&e))?;
        post_inference(artifacts, &self.config, &self.plda)
            .map_err(|e| DiarError::Post(e.to_string()))
    }
}

impl DiarBackend for SpeakrsBackend {
    type Inference = SpeakrsInference;

    fn capabilities(&self) -> &DiarCapabilities {
        &self.caps
    }

    fn infer(&mut self, inputs: &[DiarInput<'_>]) -> Vec<Result<SpeakrsInference, DiarError>> {
        let mut pipeline = match DiarizationPipeline::new_with_config(
            &mut self.seg,
            &mut self.emb,
            &self.models_dir,
            self.config.clone(),
        ) {
            Ok(p) => p,
            Err(e) => return inputs.iter().map(|_| Err(classify(&e))).collect(),
        };
        if let [one] = inputs {
            let r = pipeline
                .run_inference_only(one.audio)
                .map(|a| SpeakrsInference {
                    file_id: one.file_id.to_owned(),
                    stage: Stage::Artifacts(Box::new(a)),
                })
                .map_err(|e| classify(&e));
            return vec![r];
        }
        let files: Vec<BatchInput<'_>> = inputs
            .iter()
            .map(|i| BatchInput {
                audio: i.audio,
                file_id: i.file_id,
            })
            .collect();
        match pipeline.run_batch_with_config(&files, &self.config) {
            Ok(results) if results.len() == inputs.len() => inputs
                .iter()
                .zip(results)
                .map(|(i, r)| {
                    Ok(SpeakrsInference {
                        file_id: i.file_id.to_owned(),
                        stage: Stage::Finished(Box::new(r)),
                    })
                })
                .collect(),
            Ok(_) => inputs
                .iter()
                .map(|_| {
                    Err(DiarError::Inference(
                        "speakrs returned the wrong number of results".into(),
                    ))
                })
                .collect(),
            Err(e) => inputs.iter().map(|_| Err(classify(&e))).collect(),
        }
    }

    fn embed(&mut self, windows: &[&[f32]]) -> Vec<Result<Vector, DiarError>> {
        windows
            .iter()
            .map(|w| {
                let v = self
                    .emb
                    .embed(w)
                    .map_err(|e| classify(&PipelineError::from(e)))?;
                let slice = v.as_slice().ok_or_else(|| {
                    DiarError::Inference("the embedding is not contiguous".into())
                })?;
                <Vector>::try_from(slice).map_err(|_| {
                    DiarError::Inference(format!(
                        "the embedding has {} dimensions, expected {EMBEDDING_DIM}",
                        slice.len()
                    ))
                })
            })
            .collect()
    }

    /// speakrs 0.8.1 has no public call that segments windows of different recordings in one
    /// batch (`run_windows` is private), so each window is one `SegmentationModel::run` of exactly
    /// one window; the batching across sessions happens at the runner: one unit per tick.
    fn segment(&mut self, windows: &[&[f32]]) -> Vec<Result<LocalActivity, DiarError>> {
        windows
            .iter()
            .map(|w| {
                let logits = self
                    .seg
                    .run(w)
                    .map_err(|e| classify(&PipelineError::from(e)))?;
                let [one] = logits.as_slice() else {
                    return Err(DiarError::Inference(format!(
                        "segmentation of one window returned {} windows",
                        logits.len()
                    )));
                };
                let values = one.as_slice().ok_or_else(|| {
                    DiarError::Inference("the segmentation output is not contiguous".into())
                })?;
                decode_powerset(values)
            })
            .collect()
    }

    /// `EmbeddingModel::embed_batch` over `MaskedEmbeddingInput`s: the masked path batch
    /// diarization and enrolment use, with the overlap-cleaned mask preferred when it keeps
    /// enough frames (speakrs' own `select_mask`).
    fn embed_masked(
        &mut self,
        windows: &[&[f32]],
        items: &[MaskedItem],
    ) -> Vec<Result<Vector, DiarError>> {
        let inputs: Option<Vec<MaskedEmbeddingInput<'_>>> = items
            .iter()
            .map(|i| {
                windows.get(i.window).map(|audio| MaskedEmbeddingInput {
                    audio,
                    mask: &i.mask,
                    clean_mask: Some(&i.clean_mask),
                })
            })
            .collect();
        let Some(inputs) = inputs else {
            let e = DiarError::InvalidInput("a masked item names no window".into());
            return items.iter().map(|_| Err(e.clone())).collect();
        };
        let rows = match self.emb.embed_batch(&inputs) {
            Ok(rows) => rows,
            Err(e) => {
                let e = classify(&PipelineError::from(e));
                return items.iter().map(|_| Err(e.clone())).collect();
            }
        };
        rows.rows()
            .into_iter()
            .map(|row| {
                row.as_slice()
                    .and_then(|s| <Vector>::try_from(s).ok())
                    .ok_or_else(|| {
                        DiarError::Inference(format!(
                            "a masked embedding is not {EMBEDDING_DIM} contiguous values"
                        ))
                    })
            })
            .collect()
    }

    fn finisher(&self) -> Arc<dyn Finisher<SpeakrsInference>> {
        Arc::new(SpeakrsFinisher {
            plda: self.plda.clone(),
            config: self.config.clone(),
        })
    }
}

/// Clustering and reconstruction; holds the PLDA transform and no model.
struct SpeakrsFinisher {
    plda: PldaTransform,
    config: PipelineConfig,
}

fn raw(result: &DiarizationResult, file_id: &str, opts: DiarOptions) -> RawDiarization {
    let turn = |s: &speakrs::segment::Segment| RawTurn {
        start: s.start,
        end: s.end,
        speaker: s.speaker.clone(),
    };
    RawDiarization {
        segments: result.segments.iter().map(turn).collect(),
        exclusive_segments: result.exclusive_segments.iter().map(turn).collect(),
        centroids: if opts.return_centroids {
            result
                .speaker_centroids()
                .into_iter()
                .map(|c| RawCentroid {
                    label: c.label,
                    embedding: c.embedding,
                    chunk_count: c.chunk_count,
                    speech_seconds: c.speech_seconds,
                })
                .collect()
        } else {
            Vec::new()
        },
        rttm: result.rttm(file_id),
    }
}

impl Finisher<SpeakrsInference> for SpeakrsFinisher {
    fn finish(&self, inf: SpeakrsInference, opts: DiarOptions) -> Result<Diarization, DiarError> {
        let result = match inf.stage {
            Stage::Finished(r) => *r,
            Stage::Artifacts(a) => post_inference(*a, &self.config, &self.plda)
                .map_err(|e| DiarError::Post(e.to_string()))?,
        };
        map_result(
            raw(&result, &inf.file_id, opts),
            opts,
            DiarTimings::default(),
        )
    }
}
