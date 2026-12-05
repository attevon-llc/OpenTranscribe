//! CTranslate2 Whisper through ct2rs for S3 and S9. Two word-timing legs over the same model:
//!
//! - `align-port`: our feature extractor (`spike_asr_common::mel`, a port of faster-whisper's),
//!   `ct2rs_sys::Whisper::{encode, generate, align}` and the port of faster-whisper's word
//!   assembly. `ct2rs::Whisper` keeps its `sys::Whisper` private, so `align` is reached through
//!   `ct2rs-sys`, pinned to the same version.
//! - `generate-segments`: `ct2rs::Whisper::generate_segments`, ct2rs's own partial port.

use std::path::Path;
use std::time::Instant;

use anyhow::{Context, Result, anyhow, bail};
use clap::ValueEnum;
use ct2rs::tokenizers::hf::Tokenizer;
use ct2rs_sys::{ComputeType, Config, Device, StorageView, Whisper, WhisperOptions};
use serde::Serialize;
use spike_asr_common::hyp::HypWord;
use spike_asr_common::mel::{FRAMES_PER_WINDOW, LogMel};
use spike_asr_common::words::whisper::{
    APPEND_PUNCTUATIONS, PREPEND_PUNCTUATIONS, SegmentSpan, clamp_and_merge,
    finalize_segment_words, words_from_alignment,
};

/// Pin recorded in every result.
pub const CT2RS_VERSION: &str = "=0.11.5 (ct2rs, ct2rs-sys), CTranslate2 4.9.x";
const MEDIAN_FILTER_WIDTH: i64 = 7;
/// Encoder frames per second (16000 // 320), faster-whisper's `tokens_per_second`.
const TOKENS_PER_SECOND: f64 = 50.0;
const WINDOW_SECONDS: f64 = 30.0;

/// Execution device.
#[derive(Debug, Clone, Copy, ValueEnum)]
pub enum DeviceArg {
    /// CPU (int8 tier).
    Cpu,
    /// CUDA; select the card with `CUDA_VISIBLE_DEVICES`.
    Cuda,
}

/// CTranslate2 compute type.
#[derive(Debug, Clone, Copy, ValueEnum)]
pub enum ComputeArg {
    /// Whatever the converted model stores.
    Default,
    /// FP32.
    Float32,
    /// INT8.
    Int8,
    /// INT8 weights, FP16 activations.
    Int8Float16,
    /// INT8 weights, FP32 activations.
    Int8Float32,
    /// FP16.
    Float16,
    /// BF16.
    Bfloat16,
}

impl ComputeArg {
    fn compute_type(self) -> ComputeType {
        match self {
            Self::Default => ComputeType::DEFAULT,
            Self::Float32 => ComputeType::FLOAT32,
            Self::Int8 => ComputeType::INT8,
            Self::Int8Float16 => ComputeType::INT8_FLOAT16,
            Self::Int8Float32 => ComputeType::INT8_FLOAT32,
            Self::Float16 => ComputeType::FLOAT16,
            Self::Bfloat16 => ComputeType::BFLOAT16,
        }
    }
}

/// Wall seconds spent per stage.
#[derive(Debug, Clone, Default, Serialize)]
pub struct Timings {
    /// Feature extraction.
    pub mel_s: f64,
    /// Encoder.
    pub encode_s: f64,
    /// Decoder (`generate`).
    pub generate_s: f64,
    /// DTW alignment (`align`).
    pub align_s: f64,
    /// Word assembly.
    pub assemble_s: f64,
}

/// Decode options of one transcription.
#[derive(Debug, Clone, Copy)]
pub struct DecodeOptions {
    /// Windows per `generate` call (the plan's batch 8 or 16).
    pub batch: usize,
    /// Beam size (faster-whisper's default is 5).
    pub beam: usize,
    /// Prompt with `<|notimestamps|>`.
    pub without_timestamps: bool,
}

/// A loaded CT2 Whisper model with its tokenizer and special-token ids.
pub struct Ct2Whisper {
    model: Whisper,
    tokenizer: Tokenizer,
    n_mels: usize,
    sot: u32,
    eot: u32,
}

impl Ct2Whisper {
    /// Loads the CT2 model directory (model.bin, tokenizer.json, preprocessor_config.json).
    ///
    /// # Errors
    /// Missing files or a CTranslate2 load failure.
    pub fn load(dir: &Path, device: DeviceArg, compute: ComputeArg) -> Result<Self> {
        let config = Config {
            device: match device {
                DeviceArg::Cpu => Device::CPU,
                DeviceArg::Cuda => Device::CUDA,
            },
            compute_type: compute.compute_type(),
            ..Config::default()
        };
        let model =
            Whisper::new(dir, config).with_context(|| format!("loading {}", dir.display()))?;
        let tokenizer = Tokenizer::new(dir).context("loading tokenizer.json")?;
        let id = |token: &str| {
            tokenizer
                .token_to_id(token)
                .ok_or_else(|| anyhow!("tokenizer has no {token}"))
        };
        Ok(Self {
            n_mels: model.n_mels(),
            sot: id("<|startoftranscript|>")?,
            eot: id("<|endoftext|>")?,
            model,
            tokenizer,
        })
    }

    /// Mel bands the model expects (80, or 128 for large-v3 and turbo).
    #[must_use]
    pub fn n_mels(&self) -> usize {
        self.n_mels
    }

    fn decode(&self, ids: &[u32]) -> String {
        self.tokenizer.decode(ids, false).unwrap_or_default()
    }

    /// Language probabilities for one 30 s window, best first, codes without brackets.
    ///
    /// # Errors
    /// CTranslate2 failure.
    pub fn detect_language(&self, window: &mut [f32]) -> Result<Vec<(String, f32)>> {
        let view = StorageView::new(&[1, self.n_mels, FRAMES_PER_WINDOW], window, Device::CPU)?;
        let result = self.model.detect_language(&view)?;
        Ok(result
            .into_iter()
            .next()
            .unwrap_or_default()
            .into_iter()
            .map(|d| {
                let code = d
                    .language
                    .trim_start_matches("<|")
                    .trim_end_matches("|>")
                    .to_owned();
                (code, d.probability)
            })
            .collect())
    }

    /// The `align-port` leg over a whole file: windows of 30 s in batches, then faster-whisper's
    /// word rules.
    ///
    /// # Errors
    /// CTranslate2 or tokenizer failure.
    pub fn transcribe(
        &self,
        mel: &LogMel,
        language: &str,
        opts: DecodeOptions,
        timings: &mut Timings,
    ) -> Result<Vec<HypWord>> {
        if mel.n_mels != self.n_mels {
            bail!(
                "features have {} mels, model wants {}",
                mel.n_mels,
                self.n_mels
            );
        }
        let lang_token = format!("<|{language}|>");
        let lang_id = self
            .tokenizer
            .token_to_id(&lang_token)
            .ok_or_else(|| anyhow!("unknown language {language}"))?;
        let transcribe_id = self
            .tokenizer
            .token_to_id("<|transcribe|>")
            .ok_or_else(|| anyhow!("tokenizer has no <|transcribe|>"))?;
        let start_sequence = [self.sot, lang_id, transcribe_id].map(|t| t as usize);
        let mut prompt = vec![
            "<|startoftranscript|>".to_owned(),
            lang_token,
            "<|transcribe|>".to_owned(),
        ];
        if opts.without_timestamps {
            prompt.push("<|notimestamps|>".to_owned());
        }
        let options = WhisperOptions {
            beam_size: opts.beam,
            ..WhisperOptions::default()
        };
        let windows = mel.frames.div_ceil(FRAMES_PER_WINDOW);
        let mut out = Vec::new();
        let mut last_speech = 0.0;
        for first in (0..windows).step_by(opts.batch.max(1)) {
            let range = first..(first + opts.batch.max(1)).min(windows);
            let mut feats: Vec<f32> = range
                .clone()
                .flat_map(|w| mel.window(w * FRAMES_PER_WINDOW))
                .collect();
            let view = StorageView::new(
                &[range.len(), self.n_mels, FRAMES_PER_WINDOW],
                &mut feats,
                Device::CPU,
            )?;
            let t = Instant::now();
            let encoded = self.model.encode(&view, false)?;
            timings.encode_s += t.elapsed().as_secs_f64();
            let t = Instant::now();
            let generated =
                self.model
                    .generate(&encoded, &vec![prompt.clone(); range.len()], &options)?;
            timings.generate_s += t.elapsed().as_secs_f64();
            let text_ids: Vec<Vec<usize>> = generated
                .iter()
                .map(|g| {
                    g.sequences_ids
                        .first()
                        .map(|ids| {
                            ids.iter()
                                .copied()
                                .filter(|t| (*t as u32) < self.eot)
                                .collect()
                        })
                        .unwrap_or_default()
                })
                .collect();
            let frames: Vec<usize> = range
                .clone()
                .map(|w| (mel.frames - w * FRAMES_PER_WINDOW).min(FRAMES_PER_WINDOW))
                .collect();
            let t = Instant::now();
            let aligned = self.model.align(
                &encoded,
                &start_sequence,
                &text_ids,
                &frames,
                MEDIAN_FILTER_WIDTH,
            )?;
            timings.align_s += t.elapsed().as_secs_f64();
            let t = Instant::now();
            for ((w, ids), result) in range.zip(&text_ids).zip(aligned) {
                let pairs: Vec<(i64, i64)> = result
                    .alignments
                    .iter()
                    .map(|a| (a.token_x, a.frame_x))
                    .collect();
                let ids32: Vec<u32> = ids.iter().map(|t| *t as u32).collect();
                let mut words = words_from_alignment(
                    &ids32,
                    self.eot,
                    language,
                    &|tokens| self.decode(tokens),
                    &pairs,
                    &result.text_token_probs,
                    TOKENS_PER_SECOND,
                );
                let (median, max_duration) =
                    clamp_and_merge(&mut words, PREPEND_PUNCTUATIONS, APPEND_PUNCTUATIONS);
                let offset = w as f64 * WINDOW_SECONDS;
                let mut span = SegmentSpan {
                    start: offset + words.first().map_or(0.0, |x| x.start),
                    end: offset + words.last().map_or(0.0, |x| x.end),
                };
                out.extend(finalize_segment_words(
                    &words,
                    offset,
                    median,
                    max_duration,
                    &mut span,
                    &mut last_speech,
                ));
            }
            timings.assemble_s += t.elapsed().as_secs_f64();
        }
        Ok(out)
    }
}

/// The `generate-segments` leg: `ct2rs::Whisper::generate_segments` over slices of `batch`
/// windows so a long file never becomes one huge batch. Times are offset by the slice start.
///
/// # Errors
/// CTranslate2 failure.
pub fn generate_segments_leg(
    dir: &Path,
    device: DeviceArg,
    compute: ComputeArg,
    samples: &[f32],
    language: &str,
    batch: usize,
    beam: usize,
) -> Result<Vec<HypWord>> {
    let config = Config {
        device: match device {
            DeviceArg::Cpu => Device::CPU,
            DeviceArg::Cuda => Device::CUDA,
        },
        compute_type: compute.compute_type(),
        ..Config::default()
    };
    let whisper =
        ct2rs::Whisper::new(dir, config).with_context(|| format!("loading {}", dir.display()))?;
    let options = ct2rs::WhisperOptions {
        beam_size: beam,
        ..ct2rs::WhisperOptions::default()
    };
    let slice_len = whisper.n_samples() * batch.max(1);
    let mut out = Vec::new();
    for (i, slice) in samples.chunks(slice_len).enumerate() {
        let offset = (i * slice_len) as f64 / whisper.sampling_rate() as f64;
        for segment in whisper.generate_segments(slice, Some(language), &options)? {
            for w in segment.words.unwrap_or_default() {
                out.push(HypWord {
                    w: w.word,
                    start: Some(offset + f64::from(w.start)),
                    end: Some(offset + f64::from(w.end)),
                    speaker: None,
                    p: Some(w.probability),
                });
            }
        }
    }
    Ok(out)
}

impl Ct2Whisper {
    /// Encoder plus decoder only, on `batch` copies of one window: the CTranslate2 load the live
    /// contention run (S6) and the batching sweep (S14) put on the GPU. No alignment.
    ///
    /// # Errors
    /// CTranslate2 failure.
    pub fn generate_burst(&self, window: &[f32], batch: usize, language: &str) -> Result<()> {
        let mut feats: Vec<f32> = (0..batch).flat_map(|_| window.iter().copied()).collect();
        let view = StorageView::new(
            &[batch, self.n_mels, FRAMES_PER_WINDOW],
            &mut feats,
            Device::CPU,
        )?;
        let encoded = self.model.encode(&view, false)?;
        let prompt = vec![
            "<|startoftranscript|>".to_owned(),
            format!("<|{language}|>"),
            "<|transcribe|>".to_owned(),
            "<|notimestamps|>".to_owned(),
        ];
        self.model
            .generate(&encoded, &vec![prompt; batch], &WhisperOptions::default())?;
        Ok(())
    }
}
