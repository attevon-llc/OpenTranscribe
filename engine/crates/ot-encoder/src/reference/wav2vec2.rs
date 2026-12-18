//! The FP32 host reference of wav2vec2 sequence classification (the gender model, plan section
//! 3.1 row 6) and of its CTC head (the word aligner, `docs/design/v080_alignment_flag_plan.md`).
//!
//! `Wav2Vec2ForSequenceClassification` and `Wav2Vec2ForCTC` in transformers 5.10.4
//! (`modeling_wav2vec2.py`), for the
//! configuration the gender model has (`feat_extract_norm = "group"`, `conv_bias = false`,
//! `do_stable_layer_norm = false`, no weighted layer sum), one clip at a time, unpadded, as
//! `SpeakerAttributeService._run_inference` calls it:
//!
//! 1. `Wav2Vec2FeatureExtractor` with `do_normalize`: zero mean, unit variance
//!    (`crate::audio::normalize`);
//! 2. `Wav2Vec2FeatureEncoder`: per convolution an im2col and a GEMM (no bias), a per-channel
//!    group norm over time after the first (`Wav2Vec2GroupNormConvLayer`), exact GELU after each;
//! 3. `Wav2Vec2FeatureProjection`: layer norm over the last convolution's channels, then a linear
//!    layer to the model width;
//! 4. `Wav2Vec2Encoder`: the positional convolution (grouped, weight norm folded at export, the
//!    last frame dropped for an even width by `Wav2Vec2SamePadLayer`), GELU, added to the input,
//!    then the encoder's layer norm; then the post-LN layers, the same block as BERT's
//!    ([`crate::reference::bert`]);
//! 5. the head: `projector` per frame, the mean over frames, `classifier`, and the softmax the
//!    service applies; or, for CTC, `lm_head` per frame (its dropout is the identity at
//!    inference), the raw logits.
//!
//! The operations are the shared ones: `ot_nn::reference::conv` for the im2col, the group norm
//! and the grouped convolution (at FP32), `ot_whisper::reference::ops` for the linear layers,
//! the layer norm and GELU. Arithmetic is `f64` inside, rounded to `f32` where PyTorch stores a
//! tensor.

use ot_nn::reference::conv::{ChannelNorm, Conv1d, GroupedConv, groupnorm_time_f32, im2col1d};

use crate::audio::{AudioBatch, AudioDims, normalize};
use crate::backend::{AudioBackend, Output};
use crate::error::EncoderError;
use crate::head::Head;
use crate::heads::{HeadWeights, classify};
use crate::layout::w2v;
use crate::manifest::Manifest;
use crate::math::Math;
use crate::reference::Stages;
use crate::reference::bert::{Layer, Linear, Rows, post_ln_block};
use crate::reference::ops::add_inplace;
use crate::weights::{TensorSource, WeightsError};

/// `nn.GroupNorm`'s default epsilon, which `Wav2Vec2GroupNormConvLayer` keeps (it does not pass
/// the config's `layer_norm_eps`).
pub(crate) const GROUP_NORM_EPS: f32 = 1e-5;

/// The whole model in `f32` host memory.
#[derive(Debug, Clone)]
pub struct HostWav2vec2 {
    math: Math,
    manifest: Manifest,
    audio: AudioDims,
    conv: Vec<Vec<f32>>,
    conv_norm: Linear,
    proj_ln: Linear,
    proj: Linear,
    pos: Linear,
    enc_ln: Linear,
    layers: Vec<Layer>,
    head: AudioHead,
}

/// The head of a wav2vec2 model in host memory.
#[derive(Debug, Clone)]
enum AudioHead {
    /// `projector` and `classifier`.
    Classify {
        projector: Linear,
        classifier: Linear,
    },
    /// `lm_head`.
    Ctc { lm_head: Linear },
}

impl HostWav2vec2 {
    /// Reads every tensor of `src` into `f32`; the arithmetic is the oracle's.
    ///
    /// # Errors
    ///
    /// [`WeightsError::Mismatch`] for a model that is not a wav2vec2 classifier, or a tensor
    /// that cannot be read.
    pub fn new(src: &dyn TensorSource) -> Result<Self, WeightsError> {
        Self::with_math(src, Math::Exact)
    }

    /// [`Self::new`] on the arithmetic `math`.
    ///
    /// # Errors
    ///
    /// As [`Self::new`].
    pub(crate) fn with_math(src: &dyn TensorSource, math: Math) -> Result<Self, WeightsError> {
        let manifest = src.manifest().clone();
        let audio = manifest
            .audio
            .clone()
            .ok_or_else(|| WeightsError::Mismatch("not an audio model".into()))?;
        let get = |name: &str| src.tensor_f32(name);
        let pair = |w: &str, b: &str| -> Result<Linear, WeightsError> { Ok((get(w)?, get(b)?)) };
        let head = match (&manifest.head, HeadWeights::new(src, &manifest.head)?) {
            (Head::MeanClassify { .. }, HeadWeights::Classify { pool, cls }) => {
                AudioHead::Classify {
                    projector: pool,
                    classifier: cls,
                }
            }
            (Head::Ctc { .. }, HeadWeights::Ctc { lm_head }) => AudioHead::Ctc { lm_head },
            _ => {
                return Err(WeightsError::Mismatch(
                    "a wav2vec2 model needs a classifier or CTC head".into(),
                ));
            }
        };
        Ok(Self {
            math,
            conv: (0..audio.conv.len())
                .map(|i| get(&w2v::conv_w(i)))
                .collect::<Result<_, _>>()?,
            conv_norm: pair(w2v::CONV_NORM_W, w2v::CONV_NORM_B)?,
            proj_ln: pair(w2v::PROJ_LN_W, w2v::PROJ_LN_B)?,
            proj: pair(w2v::PROJ_W, w2v::PROJ_B)?,
            pos: pair(w2v::POS_CONV_W, w2v::POS_CONV_B)?,
            enc_ln: pair(w2v::ENC_LN_W, w2v::ENC_LN_B)?,
            layers: (0..manifest.dims.num_layers)
                .map(|i| Layer::read(src, i))
                .collect::<Result<_, _>>()?,
            head,
            audio,
            manifest,
        })
    }

    /// The feature encoder and projection of one clip: `[frames][d]`. Records `conv<k>` and
    /// `proj` under `prefix` when `stages` is given.
    fn front(
        &self,
        clip: &[f32],
        mut stages: Option<&mut Stages>,
        prefix: &str,
    ) -> Result<Vec<f32>, EncoderError> {
        let mut h = if self.audio.normalize {
            normalize(clip)
        } else {
            clip.to_vec()
        };
        record(&mut stages, prefix, "input", &h);
        let (mut c_in, mut frames) = (1, clip.len());
        for (k, (layer, w)) in self.audio.conv.iter().zip(&self.conv).enumerate() {
            let shape = Conv1d {
                batch: 1,
                c_in,
                frames_in: frames,
                k: layer.kernel,
                stride: layer.stride,
                pad: 0,
            };
            let mut y = self
                .math
                .linear(&im2col1d(&h, shape), layer.kernel * c_in, w, None)?;
            frames = shape.frames_out();
            if k == 0 {
                let norm = ChannelNorm {
                    batch: 1,
                    channels: layer.channels,
                    frames,
                    eps: GROUP_NORM_EPS,
                };
                y = groupnorm_time_f32(&y, &self.conv_norm.0, &self.conv_norm.1, norm);
            }
            self.math.gelu(&mut y);
            record(&mut stages, prefix, &format!("conv{k}"), &y);
            (h, c_in) = (y, layer.channels);
        }
        let eps = self.manifest.dims.layer_norm_eps;
        let normed = self
            .math
            .layer_norm(&h, c_in, (&self.proj_ln.0, &self.proj_ln.1), eps)?;
        let x = self
            .math
            .linear(&normed, c_in, &self.proj.0, Some(&self.proj.1))?;
        record(&mut stages, prefix, "proj", &x);
        Ok(x)
    }

    /// The encoder's last hidden state of one clip, `[frames][d]`, recording `enc_in` and
    /// `layer<k>` too.
    fn hidden(
        &self,
        clip: &[f32],
        mut stages: Option<&mut Stages>,
        prefix: &str,
    ) -> Result<Vec<f32>, EncoderError> {
        let dims = &self.manifest.dims;
        let d = dims.hidden_size;
        let mut x = self.front(clip, stages.as_deref_mut(), prefix)?;
        let frames = x.len() / d;
        let shape = GroupedConv {
            batch: 1,
            channels: d,
            groups: self.audio.pos_conv_groups,
            frames_in: frames,
            k: self.audio.pos_conv_kernel,
            pad: self.audio.pos_conv_kernel / 2,
        };
        let mut pos = self
            .math
            .grouped_conv(&x, (&self.pos.0, &self.pos.1), shape)?;
        self.math.gelu(&mut pos);
        add_inplace(&mut x, &pos);
        x = self
            .math
            .layer_norm(&x, d, (&self.enc_ln.0, &self.enc_ln.1), dims.layer_norm_eps)?;
        record(&mut stages, prefix, "enc_in", &x);
        let rows = Rows {
            seq: frames,
            lens: &[frames],
        };
        for (k, layer) in self.layers.iter().enumerate() {
            post_ln_block(&self.math, layer, &mut x, rows, dims)?;
            record(&mut stages, prefix, &format!("layer{k}"), &x);
        }
        Ok(x)
    }

    /// The head over one clip's hidden state: `projector` per frame, then the mean over frames
    /// (`hidden_states.mean(dim=1)` without an attention mask), `[proj]`.
    fn pooled(&self, hidden: &[f32], projector: &Linear) -> Result<Vec<f32>, EncoderError> {
        let d = self.manifest.dims.hidden_size;
        let projected = self
            .math
            .linear(hidden, d, &projector.0, Some(&projector.1))?;
        let width = projector.1.len();
        let frames = (projected.len() / width.max(1)).max(1) as f64;
        Ok((0..width)
            .map(|c| {
                let sum: f64 = projected.chunks_exact(width).map(|t| f64::from(t[c])).sum();
                (sum / frames) as f32
            })
            .collect())
    }

    /// The forward pass and the head over every clip, recording `stages` (names `c<i>.<stage>`)
    /// when given.
    ///
    /// # Errors
    ///
    /// [`EncoderError`] when a clip does not fit the model.
    pub fn run_with_stages(
        &self,
        batch: &AudioBatch,
        mut stages: Option<&mut Stages>,
    ) -> Result<Output, EncoderError> {
        batch.check(&self.manifest)?;
        let d = self.manifest.dims.hidden_size;
        match (&self.manifest.head, &self.head) {
            (
                Head::MeanClassify {
                    labels, activation, ..
                },
                AudioHead::Classify {
                    projector,
                    classifier,
                },
            ) => {
                let mut logits = Vec::with_capacity(batch.rows() * labels.len());
                for row in 0..batch.rows() {
                    let prefix = format!("c{row}");
                    let hidden = self.hidden(batch.clip(row), stages.as_deref_mut(), &prefix)?;
                    let pooled = self.pooled(&hidden, projector)?;
                    record(&mut stages, &prefix, "pooled", &pooled);
                    let width = pooled.len();
                    logits.extend(self.math.linear(
                        &pooled,
                        width,
                        &classifier.0,
                        Some(&classifier.1),
                    )?);
                }
                let scores = classify::activate(&logits, labels.len(), *activation);
                Ok(Output::Scores {
                    labels: labels.clone(),
                    logits,
                    scores,
                })
            }
            (Head::Ctc { vocab, .. }, AudioHead::Ctc { lm_head }) => {
                let mut logits = Vec::new();
                for row in 0..batch.rows() {
                    let prefix = format!("c{row}");
                    let hidden = self.hidden(batch.clip(row), stages.as_deref_mut(), &prefix)?;
                    let frames = self.math.linear(&hidden, d, &lm_head.0, Some(&lm_head.1))?;
                    record(&mut stages, &prefix, "logits", &frames);
                    logits.extend(frames);
                }
                Ok(Output::Frames {
                    vocab: vocab.len(),
                    logits,
                })
            }
            _ => Err(EncoderError::Shape(
                "the head does not match its weights".into(),
            )),
        }
    }
}

fn record(stages: &mut Option<&mut Stages>, prefix: &str, name: &str, values: &[f32]) {
    if let Some(s) = stages.as_deref_mut() {
        s.insert(format!("{prefix}.{name}"), values.to_vec());
    }
}

impl AudioBackend for HostWav2vec2 {
    fn manifest(&self) -> &Manifest {
        &self.manifest
    }

    fn run(&self, batch: &AudioBatch) -> Result<Output, EncoderError> {
        self.run_with_stages(batch, None)
    }
}
