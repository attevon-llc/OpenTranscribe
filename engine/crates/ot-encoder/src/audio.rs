//! The audio side of the runtime: a wav2vec2 front end's dimensions and the clips it takes.
//!
//! `Wav2Vec2Config` (transformers 5.10.4,
//! <https://huggingface.co/docs/transformers/v5.10.4/en/model_doc/wav2vec2#transformers.Wav2Vec2Config>)
//! describes the feature encoder as `conv_dim`, `conv_kernel` and `conv_stride` (no padding),
//! the positional embedding as one grouped convolution (`num_conv_pos_embeddings`,
//! `num_conv_pos_embedding_groups`), and `Wav2Vec2FeatureExtractor`'s `preprocessor_config.json`
//! adds `do_normalize` and the sampling rate. [`AudioDims`] is that, as data in the manifest.
//!
//! [`AudioBatch`] holds whole clips, one row each, **never padded**: the group norm of the first
//! convolution is a statistic over the whole clip, and `transformers` runs this model without an
//! attention mask (`return_attention_mask: false` for `feat_extract_norm = "group"`), so a padded
//! row would not be the clip the Python service classifies. The device path does pad, to its
//! length buckets, and masks the padding in every stage that sees a whole clip (see
//! `families::wav2vec2`), so it still returns the clip's own output; the batch it is given stays
//! unpadded. The Python service classifies one clip per call
//! (`SpeakerAttributeService._run_inference`).

use serde::{Deserialize, Serialize};

use crate::error::EncoderError;
use crate::manifest::Manifest;

/// One convolution of the feature encoder.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct ConvLayer {
    /// Output channels (`conv_dim[i]`).
    pub channels: usize,
    /// Kernel width (`conv_kernel[i]`).
    pub kernel: usize,
    /// Stride (`conv_stride[i]`).
    pub stride: usize,
}

/// A wav2vec2 front end: the feature encoder, the positional convolution and the input rule.
///
/// Only what the gender model uses is representable: a group norm on the first convolution and
/// none after (`feat_extract_norm = "group"`), no convolution bias, post-LN layers
/// (`do_stable_layer_norm = false`); the exporter refuses the other variants.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct AudioDims {
    /// The feature encoder's convolutions, in order; the first takes one channel.
    pub conv: Vec<ConvLayer>,
    /// Width of the positional convolution (`num_conv_pos_embeddings`); padding is half of it
    /// and an even width drops the last frame (`Wav2Vec2SamePadLayer`).
    pub pos_conv_kernel: usize,
    /// Its groups (`num_conv_pos_embedding_groups`).
    pub pos_conv_groups: usize,
    /// Samples per second the model was trained at.
    pub sampling_rate: u32,
    /// Whether each clip is scaled to zero mean and unit variance first (`do_normalize`).
    pub normalize: bool,
}

/// The longest clip an exported audio model takes, in seconds: the Python service's centre crop
/// (`speaker_attribute_service.DEFAULT_MAX_CLIP_SECONDS`, issue #1066), kept by owner decision O-6.
/// The crop itself is the caller's window policy; the runtime refuses
/// a longer clip, which also bounds the device scratch.
pub const MAX_CLIP_SECONDS: usize = 20;

/// `zero_mean_unit_var_norm`'s epsilon (`feature_extraction_wav2vec2.py`).
pub const NORMALIZE_EPS: f64 = 1e-7;

impl AudioDims {
    /// Channels out of the last convolution, the feature projection's input width.
    #[must_use]
    pub fn feature_width(&self) -> usize {
        self.conv.last().map_or(0, |c| c.channels)
    }

    /// Frames out of the feature encoder for a clip of `samples`; 0 when it is too short for a
    /// frame (`nn.Conv1d` without padding: `floor((n - k) / s) + 1` per layer).
    #[must_use]
    pub fn frames(&self, samples: usize) -> usize {
        self.conv.iter().fold(samples, |n, c| {
            if n < c.kernel || c.stride == 0 {
                0
            } else {
                (n - c.kernel) / c.stride + 1
            }
        })
    }

    /// The shortest clip that gives one frame (400 samples, 25 ms, for wav2vec2-base).
    #[must_use]
    pub fn min_samples(&self) -> usize {
        self.conv
            .iter()
            .rev()
            .fold(1, |n, c| (n - 1) * c.stride + c.kernel)
    }

    /// Checks the convolutions chain and the positional convolution's groups divide `d`.
    ///
    /// # Errors
    ///
    /// A message naming the first inconsistency.
    pub fn validate(&self, d: usize) -> Result<(), String> {
        if self.conv.is_empty() {
            return Err("a feature encoder without convolutions".into());
        }
        if self
            .conv
            .iter()
            .any(|c| c.channels == 0 || c.kernel == 0 || c.stride == 0)
        {
            return Err("a convolution with a zero dimension".into());
        }
        if self.pos_conv_kernel == 0
            || self.pos_conv_groups == 0
            || !d.is_multiple_of(self.pos_conv_groups)
        {
            return Err(format!(
                "positional convolution of width {} in {} groups over {d} channels",
                self.pos_conv_kernel, self.pos_conv_groups
            ));
        }
        if self.sampling_rate == 0 {
            return Err("a sampling rate of zero".into());
        }
        Ok(())
    }
}

/// Clips of mono PCM at the model's sampling rate, one row each, unpadded.
#[derive(Debug, Clone, PartialEq)]
pub struct AudioBatch {
    samples: Vec<f32>,
    starts: Vec<usize>,
}

impl AudioBatch {
    /// A batch of `clips` (each copied once into one buffer).
    #[must_use]
    pub fn new(clips: &[&[f32]]) -> Self {
        let mut samples = Vec::with_capacity(clips.iter().map(|c| c.len()).sum());
        let mut starts = Vec::with_capacity(clips.len() + 1);
        for clip in clips {
            starts.push(samples.len());
            samples.extend_from_slice(clip);
        }
        starts.push(samples.len());
        Self { samples, starts }
    }

    /// Clips in the batch.
    #[must_use]
    pub fn rows(&self) -> usize {
        self.starts.len().saturating_sub(1)
    }

    /// Clip `row`; empty for a row outside the batch.
    #[must_use]
    pub fn clip(&self, row: usize) -> &[f32] {
        match (self.starts.get(row), self.starts.get(row + 1)) {
            (Some(&a), Some(&b)) => &self.samples[a..b],
            _ => &[],
        }
    }

    /// Checks every clip against the model: an audio model, at least one frame long, at most
    /// the manifest's `max_seq_length` samples, every sample finite.
    ///
    /// # Errors
    ///
    /// [`EncoderError::Shape`] for a text model, an empty batch, a short or non-finite clip;
    /// [`EncoderError::TooLong`] for a clip past the limit.
    pub fn check(&self, manifest: &Manifest) -> Result<(), EncoderError> {
        let audio = manifest
            .audio
            .as_ref()
            .ok_or_else(|| EncoderError::Shape("clips given to a text model".into()))?;
        if self.rows() == 0 {
            return Err(EncoderError::Shape("an empty batch".into()));
        }
        for row in 0..self.rows() {
            let clip = self.clip(row);
            if clip.len() < audio.min_samples() {
                return Err(EncoderError::Shape(format!(
                    "clip {row}: {} samples, the model needs at least {}",
                    clip.len(),
                    audio.min_samples()
                )));
            }
            if clip.len() > manifest.max_seq_length {
                return Err(EncoderError::TooLong {
                    len: clip.len(),
                    max: manifest.max_seq_length,
                });
            }
            if clip.iter().any(|v| !v.is_finite()) {
                return Err(EncoderError::Shape(format!(
                    "clip {row}: a sample is not finite"
                )));
            }
        }
        Ok(())
    }
}

/// `zero_mean_unit_var_norm` of one clip: `(x - mean) / sqrt(var + 1e-7)`, biased variance,
/// statistics in `f64`, values rounded to `f32`.
#[must_use]
pub fn normalize(clip: &[f32]) -> Vec<f32> {
    let n = clip.len().max(1) as f64;
    let mean = clip.iter().map(|v| f64::from(*v)).sum::<f64>() / n;
    let var = clip
        .iter()
        .map(|v| (f64::from(*v) - mean).powi(2))
        .sum::<f64>()
        / n;
    let scale = 1.0 / (var + NORMALIZE_EPS).sqrt();
    clip.iter()
        .map(|v| ((f64::from(*v) - mean) * scale) as f32)
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn base() -> AudioDims {
        let layer = |channels, kernel, stride| ConvLayer {
            channels,
            kernel,
            stride,
        };
        AudioDims {
            conv: vec![
                layer(512, 10, 5),
                layer(512, 3, 2),
                layer(512, 3, 2),
                layer(512, 3, 2),
                layer(512, 3, 2),
                layer(512, 2, 2),
                layer(512, 2, 2),
            ],
            pos_conv_kernel: 128,
            pos_conv_groups: 16,
            sampling_rate: 16_000,
            normalize: true,
        }
    }

    #[test]
    fn wav2vec2_base_gives_a_frame_per_20_ms() {
        let dims = base();
        // transformers' `_get_feat_extract_output_lengths`: 20 s -> 999 frames, 5 s -> 249
        assert_eq!(dims.frames(320_000), 999);
        assert_eq!(dims.frames(80_000), 249);
        assert_eq!(dims.min_samples(), 400);
        assert_eq!(dims.frames(400), 1);
        assert_eq!(dims.frames(399), 0);
        assert_eq!(dims.validate(768), Ok(()));
        assert!(dims.validate(760).is_err());
    }

    #[test]
    fn clips_are_rows_without_padding() {
        let batch = AudioBatch::new(&[&[1.0, 2.0, 3.0], &[4.0]]);
        assert_eq!(batch.rows(), 2);
        assert_eq!(batch.clip(0), [1.0, 2.0, 3.0]);
        assert_eq!(batch.clip(1), [4.0]);
        assert!(batch.clip(2).is_empty());
    }

    #[test]
    fn normalised_clips_have_zero_mean_and_unit_variance() {
        let x: Vec<f32> = (0..1000)
            .map(|i| (i as f32 * 0.01).sin() * 0.3 + 0.1)
            .collect();
        let y = normalize(&x);
        let mean = y.iter().map(|v| f64::from(*v)).sum::<f64>() / 1000.0;
        let var = y
            .iter()
            .map(|v| (f64::from(*v) - mean).powi(2))
            .sum::<f64>()
            / 1000.0;
        assert!(mean.abs() < 1e-6, "{mean}");
        assert!((var - 1.0).abs() < 1e-5, "{var}");
    }
}
