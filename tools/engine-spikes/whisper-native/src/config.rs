//! Hugging Face `config.json` and `generation_config.json` of a Whisper checkpoint, and the
//! dimensions the kernels support
//!
//! Every dimension and the alignment heads are read from the checkpoint, never assumed
//! (`v080_rust_whisper_survey.md` §4): mel bins are 80 or 128, decoder depth 2 to 32 and the
//! alignment head count 6 to 20 across the variants the manifest must load.

use std::collections::BTreeMap;
use std::path::Path;

use serde::{Deserialize, Serialize};

use crate::error::{Error, Result, read_json};

/// Width of every attention head of every Whisper size; the kernels are built for it
pub const HEAD_DIM: usize = 64;
/// Encoder positions of a 30 s window (3000 mel frames halved by the stride-2 conv)
pub const ENCODER_POSITIONS: usize = 1500;
/// Mel frames of a 30 s window at a 10 ms hop
pub const MEL_FRAMES: usize = 3000;

/// The fields of Hugging Face `WhisperConfig` the engine reads
#[derive(Debug, Clone, Deserialize)]
pub struct HfConfig {
    /// Model width
    pub d_model: usize,
    /// Encoder blocks
    pub encoder_layers: usize,
    /// Decoder blocks
    pub decoder_layers: usize,
    /// Encoder attention heads
    pub encoder_attention_heads: usize,
    /// Decoder attention heads
    pub decoder_attention_heads: usize,
    /// Encoder MLP width
    pub encoder_ffn_dim: usize,
    /// Decoder MLP width
    pub decoder_ffn_dim: usize,
    /// Mel bins of the input features
    pub num_mel_bins: usize,
    /// Vocabulary size
    pub vocab_size: usize,
    /// Encoder positions
    pub max_source_positions: usize,
    /// Decoder positions
    pub max_target_positions: usize,
}

/// The fields of Hugging Face `GenerationConfig` the engine reads
#[derive(Debug, Clone, Deserialize)]
pub struct HfGenerationConfig {
    /// `[decoder layer, head]` pairs whose cross-attention follows the audio in time
    pub alignment_heads: Option<Vec<[usize; 2]>>,
    /// Tokens suppressed at the first generated position
    #[serde(default)]
    pub begin_suppress_tokens: Vec<u32>,
    /// `<|startoftranscript|>`
    pub decoder_start_token_id: u32,
    /// `<|endoftext|>`
    pub eos_token_id: u32,
    /// `<|notimestamps|>`
    pub no_timestamps_token_id: u32,
    /// `false` for the English-only models
    #[serde(default = "multilingual_default")]
    pub is_multilingual: bool,
    /// `"<|en|>"` to its token
    #[serde(default)]
    pub lang_to_id: BTreeMap<String, u32>,
    /// `"transcribe"` / `"translate"` to their tokens
    #[serde(default)]
    pub task_to_id: BTreeMap<String, u32>,
}

fn multilingual_default() -> bool {
    true
}

/// Validated model dimensions, as the manifest records them
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct ModelDims {
    /// Model width (1280 for every large variant)
    pub d_model: usize,
    /// Attention heads, `d_model / 64`
    pub heads: usize,
    /// MLP width
    pub ffn: usize,
    /// Encoder blocks
    pub encoder_layers: usize,
    /// Decoder blocks
    pub decoder_layers: usize,
    /// Mel bins (80 or 128)
    pub n_mels: usize,
    /// Vocabulary size
    pub vocab: usize,
    /// Decoder positions (448)
    pub max_target_positions: usize,
}

impl ModelDims {
    /// Checks a config against what the kernels support
    ///
    /// # Errors
    ///
    /// [`Error::Invalid`] naming the first unsupported dimension
    pub fn from_hf(c: &HfConfig) -> Result<Self> {
        let heads = c.encoder_attention_heads;
        let checks = [
            (heads * HEAD_DIM == c.d_model, "heads of width 64"),
            (
                c.decoder_attention_heads == heads,
                "equal encoder and decoder heads",
            ),
            (c.decoder_ffn_dim == c.encoder_ffn_dim, "equal MLP widths"),
            (
                c.max_source_positions == ENCODER_POSITIONS,
                "1500 encoder positions",
            ),
            (c.d_model.is_multiple_of(128), "a width divisible by 128"),
            (
                c.encoder_ffn_dim.is_multiple_of(8),
                "an MLP width divisible by 8",
            ),
            (
                (16..=448).contains(&c.max_target_positions),
                "16 to 448 decoder positions",
            ),
            (
                (1..=64).contains(&c.encoder_layers) && (1..=64).contains(&c.decoder_layers),
                "1 to 64 layers",
            ),
            (matches!(c.num_mel_bins, 80 | 128), "80 or 128 mel bins"),
        ];
        if let Some((_, need)) = checks.iter().find(|(ok, _)| !ok) {
            return Err(Error::invalid(format!(
                "unsupported Whisper shape {c:?}: the kernels need {need}"
            )));
        }
        Ok(Self {
            d_model: c.d_model,
            heads,
            ffn: c.encoder_ffn_dim,
            encoder_layers: c.encoder_layers,
            decoder_layers: c.decoder_layers,
            n_mels: c.num_mel_bins,
            vocab: c.vocab_size,
            max_target_positions: c.max_target_positions,
        })
    }
}

/// Where a manifest's alignment heads came from
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum HeadsSource {
    /// `generation_config.json`'s `alignment_heads`
    GenerationConfig,
    /// Absent there: every head of the second half of the decoder, the default of
    /// `openai/whisper` `model.py` and CTranslate2's converter
    DefaultSecondHalf,
}

/// The alignment heads of a checkpoint, validated against its dimensions
///
/// # Errors
///
/// [`Error::Invalid`] for an empty list, a duplicate, or a pair outside the model
pub fn alignment_heads(
    g: &HfGenerationConfig,
    dims: &ModelDims,
) -> Result<(Vec<[usize; 2]>, HeadsSource)> {
    let (heads, source) = match &g.alignment_heads {
        Some(h) => (h.clone(), HeadsSource::GenerationConfig),
        None => (
            (dims.decoder_layers / 2..dims.decoder_layers)
                .flat_map(|l| (0..dims.heads).map(move |h| [l, h]))
                .collect(),
            HeadsSource::DefaultSecondHalf,
        ),
    };
    let mut unique = heads.clone();
    unique.sort_unstable();
    unique.dedup();
    if heads.is_empty() || unique.len() != heads.len() {
        return Err(Error::invalid("alignment_heads is empty or has duplicates"));
    }
    if let Some(bad) = heads
        .iter()
        .find(|[l, h]| *l >= dims.decoder_layers || *h >= dims.heads)
    {
        return Err(Error::invalid(format!(
            "alignment head {bad:?} is outside the model"
        )));
    }
    Ok((heads, source))
}

/// Loads both configs from a Hugging Face snapshot directory
///
/// # Errors
///
/// Fails when either file is missing, malformed or describes an unsupported shape
pub fn load_snapshot(dir: &Path) -> Result<(ModelDims, HfGenerationConfig)> {
    let c: HfConfig = read_json(&dir.join("config.json"))?;
    let g: HfGenerationConfig = read_json(&dir.join("generation_config.json"))?;
    Ok((ModelDims::from_hf(&c)?, g))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture(name: &str) -> std::path::PathBuf {
        Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("tests/fixtures/hf")
            .join(name)
    }

    fn load(name: &str) -> (ModelDims, Vec<[usize; 2]>, HeadsSource) {
        let (d, g) = load_snapshot(&fixture(name)).unwrap_or_else(|e| panic!("{name}: {e}"));
        let (h, s) = alignment_heads(&g, &d).unwrap_or_else(|e| panic!("{name}: {e}"));
        (d, h, s)
    }

    #[test]
    fn every_variant_the_spike_must_load_loads() {
        // survey §4: decoder depth, mel bins and head count differ per variant
        let cases = [
            ("whisper-large-v3-turbo", 4, 6),
            ("whisper-large-v3", 32, 10),
            ("distil-large-v3.5", 2, 20),
            ("CrisperWhisper", 32, 0),
        ];
        for (name, layers, n_heads) in cases {
            let (d, h, s) = load(name);
            assert_eq!(
                (d.d_model, d.heads, d.n_mels),
                (1280, 20, 128),
                "{name} width"
            );
            assert_eq!(d.decoder_layers, layers, "{name} decoder layers");
            assert_eq!(s, HeadsSource::GenerationConfig, "{name} heads source");
            if n_heads > 0 {
                assert_eq!(h.len(), n_heads, "{name} alignment heads");
            }
        }
    }

    #[test]
    fn turbo_heads_are_read_not_assumed() {
        let (_, h, _) = load("whisper-large-v3-turbo");
        assert_eq!(h, vec![[2, 4], [2, 11], [3, 3], [3, 6], [3, 11], [3, 14]]);
    }

    #[test]
    fn missing_heads_default_to_the_second_half() {
        let (d, mut g) = load_snapshot(&fixture("whisper-large-v3-turbo")).unwrap_or_else(|e| {
            panic!("{e}");
        });
        g.alignment_heads = None;
        let (h, s) = alignment_heads(&g, &d).unwrap_or_else(|e| panic!("{e}"));
        assert_eq!(s, HeadsSource::DefaultSecondHalf);
        assert_eq!(h.len(), 2 * 20);
        assert_eq!(h[0], [2, 0]);
    }

    #[test]
    fn heads_outside_the_model_are_rejected() {
        let (d, mut g) = load_snapshot(&fixture("whisper-large-v3-turbo")).unwrap_or_else(|e| {
            panic!("{e}");
        });
        g.alignment_heads = Some(vec![[4, 0]]);
        assert!(alignment_heads(&g, &d).is_err());
        g.alignment_heads = Some(vec![[1, 1], [1, 1]]);
        assert!(alignment_heads(&g, &d).is_err());
    }

    #[test]
    fn unsupported_shapes_are_rejected() {
        let mut c: HfConfig = read_json(&fixture("whisper-large-v3-turbo").join("config.json"))
            .unwrap_or_else(|e| panic!("{e}"));
        c.encoder_attention_heads = 16; // head width 80
        assert!(ModelDims::from_hf(&c).is_err());
    }
}
