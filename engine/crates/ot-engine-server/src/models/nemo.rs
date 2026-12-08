//! A NeMo checkpoint (`.nemo`) written in scriptrs' native layout: `model.safetensors` and
//! `vocab.txt`. Two families: a cache-aware streaming RNNT, the one
//! `scriptrs::StreamingModel::from_native_dir` loads, and a Parakeet TDT (the 110M hybrid
//! `parakeet-tdt_ctc-110m`, run on its TDT head by `scriptrs::ParakeetDeployment::tdt_ctc_110m`;
//! its CTC decoder is not copied). The conversion is the same; the family fixes the config and
//! the joint's width (a TDT joint has a duration head).
//!
//! NVIDIA publishes the streaming models as `.nemo` archives (a tar, gzipped for some models, of
//! `model_config.yaml`, the SentencePiece tokenizer and `model_weights.ckpt`, a PyTorch pickle of
//! the state dict). scriptrs reads only its native files, which its own exporter writes from that
//! archive
//! (`dev-tools/nemo/export_native.py`, scriptrs 0.5.1: `export_streaming`, `float_tensors`,
//! `streaming_config`, `write_vocab`). This module is the same conversion, run on the operator's
//! machine by `ot-engine models convert` (FD-4: download the original, convert locally):
//!
//! - **weights** ([`STREAMING_WEIGHTS`]): every tensor under the prefixes the native runtime reads
//!   (`encoder.`, `decoder.`, `joint.`, `preprocessor.featurizer.`, `prompt_kernel.`) except
//!   BatchNorm's batch counters, as f32, under its NeMo name; the header carries the exporter's
//!   metadata, whose `config` is the model's settings with NeMo's defaults filled in. The tensors
//!   are not changed: layout work (folding, transposes) is the runtime's, at load.
//! - **vocabulary** ([`STREAMING_VOCAB`]): the SentencePiece pieces in id order, `<piece> <id>` per
//!   line, then the RNNT blank `<blk> <vocab_size>`. The pieces are read from the archive's
//!   `_tokenizer.model` (SentencePiece's `ModelProto`, whose `pieces` are in id order), the file
//!   the exporter's `write_vocab` reads through `SentencePieceProcessor.id_to_piece`; not every
//!   archive also carries the text `_tokenizer.vocab` (Nemotron 3.5 ASR Streaming has none).
//! - **language prompts**: a multilingual checkpoint (Nemotron 3.5 ASR Streaming) also keeps its
//!   prompt projector (`prompt_kernel.`), and its config its prompt table (`prompt`: the
//!   `model_defaults.num_prompts` and `prompt_dictionary` of its YAML, the exporter's
//!   `streaming_config`), from which scriptrs opens a stream in a language.
//!
//! The exporter resolves the defaults by importing NeMo and reading each module's constructor; a
//! Rust process cannot. The resolved `config` of each supported checkpoint is therefore kept here,
//! keyed by the checkpoint's sha256: the manifest pins that hash, so the archive (and the YAML in
//! it) is exactly the one the config was resolved from, and an unknown checkpoint is refused rather
//! than guessed at. The values are the archive's `model_config.yaml` with NeMo 3.0.0's constructor
//! defaults for the keys it leaves out (`AudioToMelSpectrogramPreprocessor`: `preemph`,
//! `mag_power`, `log_zero_guard_*`, `exact_pad`, `lowfreq`, `highfreq`, `mel_norm`;
//! `ConformerEncoder`: `global_tokens`; `RNNTJoint`: `num_extra_outputs`), the version scriptrs'
//! exporter pins (`dev-tools/nemo/uv.lock`); scriptrs validates every one of them at load.
//!
//! Docs: <https://docs.rs/tar/0.4.46/tar/struct.Archive.html>,
//! <https://docs.rs/flate2/1.1.11/flate2/bufread/struct.MultiGzDecoder.html>,
//! <https://www.zlib.net/zlib_tech.html> (deflate's 1032:1 limit),
//! <https://github.com/google/sentencepiece/blob/v0.2.0/src/sentencepiece_model.proto>,
//! <https://docs.rs/prost/0.14.6/prost/trait.Message.html>,
//! <https://docs.rs/candle-core/0.11.1/candle_core/pickle/fn.read_all.html>,
//! <https://docs.rs/scriptrs/0.5.1/scriptrs/struct.StreamingModel.html>.

use std::collections::{BTreeMap, HashMap};
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::Path;

use candle_core::{DType, Tensor, pickle};

use super::ModelsError;

/// `model.safetensors` of a streaming set, from its `.nemo`.
pub const STREAMING_WEIGHTS: &str = "nemo-streaming-weights";
/// `vocab.txt` of a streaming set, from its `.nemo`.
pub const STREAMING_VOCAB: &str = "nemo-streaming-vocab";
/// `model.safetensors` of a Parakeet TDT set, from its `.nemo`.
pub const TDT_WEIGHTS: &str = "nemo-tdt-weights";
/// `vocab.txt` of a Parakeet TDT set, from its `.nemo`.
pub const TDT_VOCAB: &str = "nemo-tdt-vocab";

/// The checkpoint prefixes the native runtime reads (`STREAMING_PREFIXES` of the exporter).
const PREFIXES: [&str; 5] = [
    "encoder.",
    "decoder.",
    "joint.",
    "preprocessor.featurizer.",
    "prompt_kernel.",
];
/// The `format` and `format_version` metadata scriptrs 0.5.1 checks.
const FORMAT: &str = "scriptrs-native";
const FORMAT_VERSION: &str = "2";
/// What the `exporter` metadata names (the Python exporter writes its nemo-toolkit version).
const EXPORTER: &str = "ot-engine models convert";

/// What a checkpoint is, which the conversion kind of the manifest names.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Family {
    /// A cache-aware streaming RNNT.
    Streaming,
    /// A Parakeet TDT.
    Tdt,
}

/// One checkpoint this module converts.
struct Checkpoint {
    /// What it is.
    family: Family,
    /// sha256 of the `.nemo` the manifest pins.
    sha256: &'static str,
    /// The runtime's model name (the exporter's directory name).
    model: &'static str,
    /// The Hub repository it is published in.
    source: &'static str,
    /// The resolved settings, as the exporter's `json.dumps(config, sort_keys=True)` writes them.
    config: &'static str,
}

/// Nemotron Speech Streaming EN 0.6B, `nvidia/nemotron-speech-streaming-en-0.6b` at
/// `ebe59e5a817142986528bbbee5dba8db7b38ed50` (`nemo_version: 2.4.0rc0` in its config).
const NEMOTRON_EN: Checkpoint = Checkpoint {
    family: Family::Streaming,
    sha256: "283638054c44f6794e74fe9af9048d78a6d9d6c058c12131856c7859a62ac9cd",
    model: "nemotron-speech-streaming-en-0.6b",
    source: "nvidia/nemotron-speech-streaming-en-0.6b",
    config: concat!(
        r#"{"decoder": {"blank_as_pad": true, "normalization_mode": null, "pred_hidden": 640, "#,
        r#""pred_rnn_layers": 2, "rnn_hidden_size": -1, "vocab_size": 1024}, "decoding": "#,
        r#"{"durations": [], "max_symbols": 10, "model_type": "rnnt"}, "encoder": "#,
        r#"{"att_context_size": [[70, 13], [70, 6], [70, 1], [70, 0]], "#,
        r#""att_context_style": "chunked_limited", "causal_downsampling": true, "#,
        r#""conv_context_size": "causal", "conv_kernel_size": 9, "conv_norm_type": "layer_norm", "#,
        r#""d_model": 1024, "feat_in": 128, "feat_out": -1, "ff_expansion_factor": 4, "#,
        r#""global_tokens": 0, "n_heads": 8, "n_layers": 24, "pos_emb_max_len": 5000, "#,
        r#""reduction": null, "self_attention_model": "rel_pos", "subsampling": "dw_striding", "#,
        r#""subsampling_conv_channels": 256, "subsampling_factor": 8, "untie_biases": true, "#,
        r#""use_bias": false, "xscaling": false}, "joint": {"activation": "relu", "#,
        r#""joint_hidden": 640, "num_classes": 1024, "num_extra_outputs": 0}, "#,
        r#""model": "nemotron-speech-streaming-en-0.6b", "preprocessor": {"exact_pad": false, "#,
        r#""features": 128, "frame_splicing": 1, "highfreq": null, "log": true, "#,
        r#""log_zero_guard_type": "add", "log_zero_guard_value": 5.960464477539063e-08, "#,
        r#""lowfreq": 0, "mag_power": 2.0, "mel_norm": "slaney", "n_fft": 512, "normalize": "NA", "#,
        r#""pad_to": 0, "pad_value": 0.0, "preemph": 0.97, "sample_rate": 16000, "#,
        r#""window": "hann", "window_size": 0.025, "window_stride": 0.01}}"#
    ),
};

/// Nemotron 3.5 ASR Streaming 0.6B, `nvidia/nemotron-3.5-asr-streaming-0.6b` at
/// `ea30d66debe3740a08b573244286791d423d6b3e` (`nemo_version: 2.8.0rc0` in its config), with its
/// language prompt table.
const NEMOTRON_35: Checkpoint = Checkpoint {
    family: Family::Streaming,
    sha256: "210214ed94039bf6bfbb9a047c7fa289628db75b103e2bf6381fa78285436a74",
    model: "nemotron-3.5-asr-streaming-0.6b",
    source: "nvidia/nemotron-3.5-asr-streaming-0.6b",
    config: concat!(
        r#"{"decoder": {"blank_as_pad": true, "normalization_mode": null, "pred_hidden": 640, "#,
        r#""pred_rnn_layers": 2, "rnn_hidden_size": -1, "vocab_size": 13087}, "#,
        r#""decoding": {"durations": [], "max_symbols": 10, "model_type": "rnnt"}, "#,
        r#""encoder": {"att_context_size": [[56, 3], [56, 0], [56, 6], [56, 13]], "#,
        r#""att_context_style": "chunked_limited", "causal_downsampling": true, "#,
        r#""conv_context_size": "causal", "conv_kernel_size": 9, "conv_norm_type": "layer_norm", "#,
        r#""d_model": 1024, "feat_in": 128, "feat_out": -1, "ff_expansion_factor": 4, "#,
        r#""global_tokens": 0, "n_heads": 8, "n_layers": 24, "pos_emb_max_len": 5000, "#,
        r#""reduction": null, "self_attention_model": "rel_pos", "subsampling": "dw_striding", "#,
        r#""subsampling_conv_channels": 256, "subsampling_factor": 8, "untie_biases": true, "#,
        r#""use_bias": false, "xscaling": false}, "joint": {"activation": "relu", "#,
        r#""joint_hidden": 640, "num_classes": 13087, "num_extra_outputs": 0}, "#,
        r#""model": "nemotron-3.5-asr-streaming-0.6b", "preprocessor": {"exact_pad": false, "#,
        r#""features": 128, "frame_splicing": 1, "highfreq": null, "log": true, "#,
        r#""log_zero_guard_type": "add", "log_zero_guard_value": 5.960464477539063e-08, "#,
        r#""lowfreq": 0, "mag_power": 2.0, "mel_norm": "slaney", "n_fft": 512, "#,
        r#""normalize": "NA", "pad_to": 0, "pad_value": 0.0, "preemph": 0.97, "#,
        r#""sample_rate": 16000, "window": "hann", "window_size": 0.025, "window_stride": 0.01}, "#,
        r#""prompt": {"dictionary": {"af-ZA": 54, "am-ET": 49, "ar": 7, "ar-AR": 7, "auto": 101, "#,
        r#""ay-BO": 81, "az-AZ": 66, "bg": 30, "bg-BG": 30, "bn-IN": 36, "cs": 22, "cs-CZ": 22, "#,
        r#""da": 25, "da-DK": 25, "de": 9, "de-DE": 9, "el": 21, "el-GR": 21, "en": 0, "#,
        r#""en-GB": 1, "en-US": 0, "enGB": 1, "es": 3, "es-ES": 2, "es-US": 3, "esES": 2, "#,
        r#""et": 60, "et-EE": 60, "fa-IR": 38, "fi": 26, "fi-FI": 26, "fr": 8, "fr-CA": 100, "#,
        r#""fr-FR": 8, "gn-PY": 82, "gu-IN": 42, "ha-NG": 50, "haw-US": 97, "he-IL": 64, "#,
        r#""hi": 6, "hi-HI": 6, "hi-IN": 6, "hr": 29, "hr-HR": 29, "hu": 23, "hu-HU": 23, "#,
        r#""hy-AM": 68, "id-ID": 34, "ig-NG": 53, "it": 15, "it-IT": 15, "ja-JA": 10, "#,
        r#""ja-JP": 10, "ka-GE": 67, "km-KH": 47, "kn-IN": 43, "ko": 14, "ko-KO": 14, "#,
        r#""ko-KR": 14, "ku-TR": 65, "ky-KG": 71, "ln-CD": 58, "lt": 31, "lt-LT": 31, "lv": 61, "#,
        r#""lv-LV": 61, "mi-NZ": 96, "ml-IN": 44, "mr-IN": 41, "ms-MY": 35, "mt-MT": 102, "#,
        r#""nah-MX": 83, "nb": 103, "nb-NO": 103, "ne-NP": 46, "nl": 16, "nl-NL": 16, "nn": 104, "#,
        r#""nn-NO": 104, "no": 27, "no-NO": 27, "ny-MW": 57, "or-KE": 59, "pl": 17, "pl-PL": 17, "#,
        r#""pt": 13, "pt-BR": 12, "pt-PT": 13, "qu-PE": 80, "ro": 20, "ro-RO": 20, "ru": 11, "#,
        r#""ru-RU": 11, "rw-RW": 55, "si-LK": 45, "sk": 28, "sk-SK": 28, "sl": 62, "sl-SI": 62, "#,
        r#""sm-WS": 98, "so-SO": 56, "sv": 24, "sv-SE": 24, "sw-KE": 48, "ta-IN": 39, "#,
        r#""te-IN": 40, "tg-TJ": 70, "th-TH": 32, "to-TO": 99, "tr": 18, "tr-TR": 18, "uk": 19, "#,
        r#""uk-UA": 19, "ur-PK": 37, "uz-UZ": 69, "vi-VN": 33, "yo-NG": 52, "zh-CN": 4, "#,
        r#""zh-TW": 5, "zh-ZH": 4, "zu-ZA": 51}, "num_prompts": 128}}"#,
    ),
};

/// NVIDIA Parakeet TDT-CTC 110M, `nvidia/parakeet-tdt_ctc-110m` at
/// `431a349f3051ab85c22b9b7a2741b5fe77065665` (`nemo_version: 1.23.0` in its config). The model
/// leaves `use_bias` out, so NeMo's default (true) applies: every encoder linear and convolution
/// has a bias, which the native CUDA encoder reads (scriptrs patch U15).
const PARAKEET_TDT_CTC_110M: Checkpoint = Checkpoint {
    family: Family::Tdt,
    sha256: "1e6b5c3bcaa390b479bd8112512ede515d2ef5b61495568f2c266d6d5e680c3a",
    model: "parakeet-tdt_ctc-110m",
    source: "nvidia/parakeet-tdt_ctc-110m",
    config: concat!(
        r#"{"decoder": {"blank_as_pad": true, "normalization_mode": null, "pred_hidden": 640, "#,
        r#""pred_rnn_layers": 1, "rnn_hidden_size": -1, "vocab_size": 1024}, "#,
        r#""decoding": {"durations": [0, 1, 2, 3, 4], "max_symbols": 10, "model_type": "tdt"}, "#,
        r#""encoder": {"att_context_size": [-1, -1], "causal_downsampling": false, "#,
        r#""conv_context_size": null, "conv_kernel_size": 9, "conv_norm_type": "batch_norm", "#,
        r#""d_model": 512, "feat_in": 80, "feat_out": -1, "ff_expansion_factor": 4, "#,
        r#""global_tokens": 0, "n_heads": 8, "n_layers": 17, "pos_emb_max_len": 5000, "#,
        r#""reduction": null, "self_attention_model": "rel_pos", "subsampling": "dw_striding", "#,
        r#""subsampling_conv_channels": 256, "subsampling_factor": 8, "untie_biases": true, "#,
        r#""use_bias": true, "xscaling": false}, "joint": {"activation": "relu", "#,
        r#""joint_hidden": 640, "num_classes": 1024, "num_extra_outputs": 5}, "#,
        r#""preprocessor": {"exact_pad": false, "features": 80, "frame_splicing": 1, "#,
        r#""highfreq": null, "log": true, "log_zero_guard_type": "add", "#,
        r#""log_zero_guard_value": 5.960464477539063e-08, "lowfreq": 0, "mag_power": 2.0, "#,
        r#""mel_norm": "slaney", "n_fft": 512, "normalize": "per_feature", "pad_to": 0, "#,
        r#""pad_value": 0.0, "preemph": 0.97, "sample_rate": 16000, "window": "hann", "#,
        r#""window_size": 0.025, "window_stride": 0.01}, "version": "tdt_ctc_110m"}"#
    ),
};

const CHECKPOINTS: [Checkpoint; 3] = [NEMOTRON_EN, NEMOTRON_35, PARAKEET_TDT_CTC_110M];

/// SentencePiece's `ModelProto`, only its `pieces` (field 1); prost skips every other field.
#[derive(Clone, PartialEq, prost::Message)]
struct TokenizerModel {
    #[prost(message, repeated, tag = "1")]
    pieces: Vec<TokenizerPiece>,
}

/// One `ModelProto.SentencePiece`, only its `piece` (field 1).
#[derive(Clone, PartialEq, prost::Message)]
struct TokenizerPiece {
    #[prost(string, optional, tag = "1")]
    piece: Option<String>,
}

fn failed(what: impl std::fmt::Display) -> ModelsError {
    ModelsError::Convert(what.to_string())
}

fn checkpoint(source_sha256: &str, family: Family) -> Result<&'static Checkpoint, ModelsError> {
    let known = CHECKPOINTS
        .iter()
        .find(|c| c.sha256 == source_sha256)
        .ok_or_else(|| {
            failed(format!(
                "no resolved config for the checkpoint with sha256 {source_sha256}"
            ))
        })?;
    if known.family != family {
        return Err(failed(format!(
            "{} is a {:?} checkpoint, not a {family:?} one",
            known.model, known.family
        )));
    }
    Ok(known)
}

/// The prompt table (`prompt.dictionary`: language tag to prompt index) of the checkpoint the
/// runtime names `model`; empty for a single-language one.
#[cfg(test)]
pub(crate) fn prompt_dictionary(model: &str) -> BTreeMap<String, u64> {
    let config = CHECKPOINTS
        .iter()
        .find(|c| c.model == model)
        .map(|c| serde_json::from_str::<serde_json::Value>(c.config))
        .and_then(Result::ok);
    config
        .as_ref()
        .and_then(|c| c["prompt"]["dictionary"].as_object())
        .map(|d| {
            d.iter()
                .filter_map(|(k, v)| Some((k.clone(), v.as_u64()?)))
                .collect()
        })
        .unwrap_or_default()
}

/// What the resolved config of `c` declares: the vocabulary size, whether it has a language
/// prompt, and how many duration logits its joint has after the vocabulary and the blank.
fn declared(c: &Checkpoint) -> Result<(usize, bool, usize), ModelsError> {
    let config: serde_json::Value =
        serde_json::from_str(c.config).map_err(|e| failed(format!("{}: config: {e}", c.model)))?;
    let vocab = config["decoder"]["vocab_size"]
        .as_u64()
        .and_then(|v| usize::try_from(v).ok())
        .ok_or_else(|| failed(format!("{}: config has no decoder vocab_size", c.model)))?;
    let durations = config["decoding"]["durations"]
        .as_array()
        .ok_or_else(|| failed(format!("{}: config has no decoding durations", c.model)))?
        .len();
    Ok((vocab, config.get("prompt").is_some(), durations))
}

/// The two bytes every gzip member starts with (RFC 1952, section 2.3.1).
const GZIP_MAGIC: [u8; 2] = [0x1f, 0x8b];
/// The most bytes deflate expands one byte to (zlib's technical details: "the limit is 1032:1").
const DEFLATE_MAX_RATIO: u64 = 1_032;

/// The tar stream of the archive at `path` and the most bytes a member of it can hold: the file's
/// length for a plain tar, deflate's maximum expansion of it for a gzipped one (NeMo writes
/// either: `tarfile.open` reads both, and Nemotron 3.5 ASR Streaming's `.nemo` is gzipped). Every
/// gzip member is read, as Python's `gzip` reads them.
fn open_archive(path: &Path) -> Result<(Box<dyn Read>, u64), ModelsError> {
    let io = |e| ModelsError::io(format!("reading {}", path.display()), e);
    let mut file = std::fs::File::open(path).map_err(io)?;
    let len = file.metadata().map_err(io)?.len();
    let mut magic = [0_u8; 2];
    let gzipped = file.read_exact(&mut magic).is_ok() && magic == GZIP_MAGIC;
    file.seek(SeekFrom::Start(0)).map_err(io)?;
    let file = std::io::BufReader::new(file);
    Ok(if gzipped {
        (
            Box::new(flate2::bufread::MultiGzDecoder::new(file)),
            len.saturating_mul(DEFLATE_MAX_RATIO),
        )
    } else {
        (Box::new(file), len)
    })
}

/// Copies the one member of `archive` whose path ends with `suffix` into `out`, reading no more
/// than the archive can hold ([`open_archive`]).
fn copy_member(archive: &Path, suffix: &str, out: &mut impl Write) -> Result<(), ModelsError> {
    let (stream, limit) = open_archive(archive)?;
    let mut tar = tar::Archive::new(stream);
    let entries = tar
        .entries()
        .map_err(|e| ModelsError::io(format!("reading {}", archive.display()), e))?;
    let mut found = 0_usize;
    for entry in entries {
        let mut entry =
            entry.map_err(|e| ModelsError::io(format!("reading {}", archive.display()), e))?;
        let matches = entry
            .path()
            .map_err(|e| ModelsError::io(format!("reading {}", archive.display()), e))?
            .to_string_lossy()
            .ends_with(suffix);
        if !matches {
            continue;
        }
        found += 1;
        if found > 1 {
            return Err(failed(format!(
                "{}: more than one member ends with `{suffix}`",
                archive.display()
            )));
        }
        if entry.size() > limit {
            return Err(failed(format!(
                "{}: `{suffix}` is {} bytes, more than the {limit} its archive holds",
                archive.display(),
                entry.size()
            )));
        }
        std::io::copy(&mut (&mut entry).take(limit), out)
            .map_err(|e| ModelsError::io(format!("extracting `{suffix}`"), e))?;
    }
    if found == 0 {
        return Err(failed(format!(
            "{}: no member ends with `{suffix}`",
            archive.display()
        )));
    }
    Ok(())
}

/// The scriptrs `vocab.txt` of the `.nemo` at `source` (pinned to `source_sha256`), written to
/// `target`: the tokenizer's pieces in id order, then the blank.
///
/// # Errors
///
/// [`ModelsError::Convert`] for an unknown checkpoint, an archive without exactly one
/// `_tokenizer.model`, a tokenizer that is not a SentencePiece model, or a piece count that is
/// not the model's vocabulary; an I/O error.
pub fn streaming_vocab(
    source: &Path,
    source_sha256: &str,
    target: &Path,
) -> Result<(), ModelsError> {
    vocab_from(
        checkpoint(source_sha256, Family::Streaming)?,
        source,
        target,
    )
}

/// The scriptrs `vocab.txt` of a Parakeet TDT `.nemo`: [`streaming_vocab`] for the other family.
///
/// # Errors
///
/// As [`streaming_vocab`], and [`ModelsError::Convert`] for a checkpoint that is not a TDT.
pub fn tdt_vocab(source: &Path, source_sha256: &str, target: &Path) -> Result<(), ModelsError> {
    vocab_from(checkpoint(source_sha256, Family::Tdt)?, source, target)
}

fn vocab_from(c: &Checkpoint, source: &Path, target: &Path) -> Result<(), ModelsError> {
    let (vocab_size, _, _) = declared(c)?;
    let mut raw = Vec::new();
    copy_member(source, "_tokenizer.model", &mut raw)?;
    let model = <TokenizerModel as prost::Message>::decode(raw.as_slice())
        .map_err(|e| failed(format!("{}: tokenizer model: {e}", c.model)))?;
    let mut text = String::new();
    let mut count = 0_usize;
    for piece in &model.pieces {
        let piece = piece
            .piece
            .as_deref()
            .filter(|p| !p.is_empty())
            .ok_or_else(|| failed(format!("{}: tokenizer piece {count} is empty", c.model)))?;
        text.push_str(&format!("{piece} {count}\n"));
        count += 1;
    }
    if count != vocab_size {
        return Err(failed(format!(
            "{}: the tokenizer has {count} pieces, the model {vocab_size}",
            c.model
        )));
    }
    text.push_str(&format!("<blk> {vocab_size}\n"));
    std::fs::write(target, text)
        .map_err(|e| ModelsError::io(format!("writing {}", target.display()), e))
}

/// The scriptrs `model.safetensors` of the `.nemo` at `source` (pinned to `source_sha256`),
/// written to `target`. The weights pickle is extracted to `<target>.ckpt` first (candle reads a
/// pickle from a file) and removed whatever happens.
///
/// # Errors
///
/// [`ModelsError::Convert`] for an unknown checkpoint, a pickle candle cannot read, a non-float
/// tensor, or a joint or prompt that disagrees with the config; an I/O error.
pub fn streaming_weights(
    source: &Path,
    source_sha256: &str,
    target: &Path,
) -> Result<(), ModelsError> {
    weights_from(
        checkpoint(source_sha256, Family::Streaming)?,
        source,
        target,
    )
}

/// The scriptrs `model.safetensors` of a Parakeet TDT `.nemo`: [`streaming_weights`] for the
/// other family. The CTC head of a hybrid (`ctc_decoder.`) is not copied: scriptrs decodes with
/// the TDT head.
///
/// # Errors
///
/// As [`streaming_weights`], and [`ModelsError::Convert`] for a checkpoint that is not a TDT.
pub fn tdt_weights(source: &Path, source_sha256: &str, target: &Path) -> Result<(), ModelsError> {
    weights_from(checkpoint(source_sha256, Family::Tdt)?, source, target)
}

fn weights_from(c: &Checkpoint, source: &Path, target: &Path) -> Result<(), ModelsError> {
    let ckpt = target.with_extension("ckpt");
    let result = extract_and_write(c, source, &ckpt, target);
    let _ = std::fs::remove_file(&ckpt);
    result
}

fn extract_and_write(
    c: &Checkpoint,
    source: &Path,
    ckpt: &Path,
    target: &Path,
) -> Result<(), ModelsError> {
    let mut out = std::io::BufWriter::new(
        std::fs::File::create(ckpt)
            .map_err(|e| ModelsError::io(format!("creating {}", ckpt.display()), e))?,
    );
    copy_member(source, "model_weights.ckpt", &mut out)?;
    out.flush()
        .map_err(|e| ModelsError::io(format!("writing {}", ckpt.display()), e))?;
    drop(out);

    let tensors = native_tensors(
        c,
        pickle::read_all(ckpt).map_err(|e| failed(format!("reading the weights pickle: {e}")))?,
    )?;
    let metadata = BTreeMap::from([
        ("format".to_owned(), FORMAT.to_owned()),
        ("format_version".to_owned(), FORMAT_VERSION.to_owned()),
        ("model".to_owned(), c.model.to_owned()),
        ("source".to_owned(), c.source.to_owned()),
        ("source_sha256".to_owned(), c.sha256.to_owned()),
        ("exporter".to_owned(), EXPORTER.to_owned()),
        ("config".to_owned(), c.config.to_owned()),
    ]);
    let unordered: HashMap<String, String> = metadata.clone().into_iter().collect();
    safetensors::serialize_to_file(tensors, Some(unordered), target)
        .map_err(|e| failed(format!("writing {}: {e}", target.display())))?;
    order_metadata(target, &metadata)?;
    // `serialize_to_file` creates the file 0600; the serving account reads it through its group.
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(target, std::fs::Permissions::from_mode(0o644))
            .map_err(|e| ModelsError::io(format!("setting the mode of {}", target.display()), e))?;
    }
    Ok(())
}

/// Rewrites the header's `__metadata__` object of the safetensors file at `path` in key order.
///
/// safetensors 0.8.0 takes the metadata as a `HashMap` and serializes it in that map's iteration
/// order, which differs from one map to the next (`std`'s `RandomState`), so a file with more than
/// one metadata key would hash differently on every conversion and could never match its pin. The
/// header is `{"__metadata__":{...},<tensors>}` (`Metadata`'s `Serialize` writes the metadata
/// first), and the same entries in key order are the same number of bytes, so they are written
/// over the unordered ones in place; the span is parsed first and must hold exactly `metadata`.
fn order_metadata(path: &Path, metadata: &BTreeMap<String, String>) -> Result<(), ModelsError> {
    const PREFIX: &[u8] = b"{\"__metadata__\":";
    let ordered = serde_json::to_vec(metadata).map_err(|e| failed(format!("metadata: {e}")))?;
    let mut file = std::fs::OpenOptions::new()
        .read(true)
        .write(true)
        .open(path)
        .map_err(|e| ModelsError::io(format!("opening {}", path.display()), e))?;
    let mut head = vec![0_u8; 8 + PREFIX.len() + ordered.len()];
    file.read_exact(&mut head)
        .map_err(|e| ModelsError::io(format!("reading {}", path.display()), e))?;
    let span = &head[8 + PREFIX.len()..];
    let written: BTreeMap<String, String> = serde_json::from_slice(span)
        .map_err(|e| failed(format!("{}: unexpected header: {e}", path.display())))?;
    if !head[8..].starts_with(PREFIX) || written != *metadata {
        return Err(failed(format!(
            "{}: the header does not start with the metadata written",
            path.display()
        )));
    }
    file.seek(SeekFrom::Start((8 + PREFIX.len()) as u64))
        .and_then(|_| file.write_all(&ordered))
        .and_then(|()| file.sync_all())
        .map_err(|e| ModelsError::io(format!("writing {}", path.display()), e))
}

/// The tensors of `state` the runtime reads, as f32, checked against the config of `c`.
fn native_tensors(
    c: &Checkpoint,
    state: Vec<(String, Tensor)>,
) -> Result<Vec<(String, Tensor)>, ModelsError> {
    let (vocab_size, prompted, durations) = declared(c)?;
    let mut out = Vec::with_capacity(state.len());
    for (name, tensor) in state {
        if !PREFIXES.iter().any(|p| name.starts_with(p)) || name.ends_with("num_batches_tracked") {
            continue;
        }
        if !tensor.dtype().is_float() {
            return Err(failed(format!(
                "{}: unexpected non-float tensor {name}",
                c.model
            )));
        }
        let tensor = match tensor.dtype() {
            DType::F32 => tensor,
            _ => tensor
                .to_dtype(DType::F32)
                .map_err(|e| failed(format!("{name}: {e}")))?,
        };
        out.push((name, tensor));
    }
    let joint_out = out
        .iter()
        .find(|(n, _)| n == "joint.joint_net.2.weight")
        .map(|(_, t)| t.dims().first().copied().unwrap_or(0))
        .ok_or_else(|| failed(format!("{}: no joint.joint_net.2.weight", c.model)))?;
    // the vocabulary, the blank, and a TDT joint's duration logits
    let expected = vocab_size + 1 + durations;
    if joint_out != expected {
        return Err(failed(format!(
            "{}: joint width {joint_out} != {expected}",
            c.model
        )));
    }
    if prompted != out.iter().any(|(n, _)| n.starts_with("prompt_kernel.")) {
        return Err(failed(format!(
            "{}: prompt table and prompt projector disagree",
            c.model
        )));
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use candle_core::Device;

    use super::*;

    fn t(dims: &[usize], dtype: DType) -> Tensor {
        Tensor::zeros(dims, dtype, &Device::Cpu).unwrap()
    }

    #[test]
    fn every_resolved_config_parses_and_names_its_model() {
        for c in &CHECKPOINTS {
            let config: serde_json::Value = serde_json::from_str(c.config).unwrap();
            match c.family {
                Family::Streaming => assert_eq!(config["model"], c.model),
                Family::Tdt => assert_eq!(config["version"], "tdt_ctc_110m"),
            }
            assert_eq!(c.sha256.len(), 64);
            let (vocab, prompted, durations) = declared(c).unwrap();
            assert!(vocab > 0, "{}", c.model);
            assert_eq!(
                prompted,
                c.model == "nemotron-3.5-asr-streaming-0.6b",
                "{}",
                c.model
            );
            assert_eq!(durations == 0, c.family == Family::Streaming, "{}", c.model);
        }
    }

    /// sha256 of `nvidia/nemotron-3.5-asr-streaming-0.6b`'s `.nemo` at
    /// `ea30d66debe3740a08b573244286791d423d6b3e`.
    const MULTILINGUAL_SHA: &str =
        "210214ed94039bf6bfbb9a047c7fa289628db75b103e2bf6381fa78285436a74";

    #[test]
    fn the_multilingual_checkpoint_is_resolved_with_its_language_prompts() {
        let c = checkpoint(MULTILINGUAL_SHA, Family::Streaming).unwrap();
        assert_eq!(c.model, "nemotron-3.5-asr-streaming-0.6b");
        assert_eq!(c.source, "nvidia/nemotron-3.5-asr-streaming-0.6b");
        let config: serde_json::Value = serde_json::from_str(c.config).unwrap();
        assert_eq!(config["prompt"]["num_prompts"], 128);
        let prompts = &config["prompt"]["dictionary"];
        assert_eq!(
            (&prompts["en-US"], &prompts["auto"]),
            (&0.into(), &101.into())
        );
        assert_eq!(
            config["encoder"]["att_context_size"],
            serde_json::json!([[56, 3], [56, 0], [56, 6], [56, 13]])
        );
        assert_eq!(declared(c).unwrap(), (13_087, true, 0));
    }

    #[test]
    fn a_prompted_checkpoint_keeps_its_prompt_projector_and_needs_it() {
        let c = checkpoint(MULTILINGUAL_SHA, Family::Streaming).unwrap();
        let joint = || {
            (
                "joint.joint_net.2.weight".to_owned(),
                t(&[13_088, 4], DType::F32),
            )
        };
        let state = vec![
            joint(),
            ("prompt_kernel.0.weight".to_owned(), t(&[2], DType::F16)),
        ];
        let out = native_tensors(c, state).unwrap();
        assert!(
            out.iter()
                .any(|(n, t)| n == "prompt_kernel.0.weight" && t.dtype() == DType::F32)
        );
        assert!(native_tensors(c, vec![joint()]).is_err());
    }

    #[test]
    fn only_the_runtime_prefixes_are_kept_as_f32_without_batch_counters() {
        let state = vec![
            ("encoder.layers.0.w".to_owned(), t(&[2], DType::F16)),
            (
                "encoder.bn.num_batches_tracked".to_owned(),
                t(&[1], DType::I64),
            ),
            ("spec_augment.x".to_owned(), t(&[1], DType::F32)),
            (
                "joint.joint_net.2.weight".to_owned(),
                t(&[1025, 4], DType::F32),
            ),
            ("preprocessor.featurizer.fb".to_owned(), t(&[3], DType::F32)),
        ];
        let out = native_tensors(&NEMOTRON_EN, state).unwrap();
        let names: Vec<&str> = out.iter().map(|(n, _)| n.as_str()).collect();
        assert_eq!(
            names,
            [
                "encoder.layers.0.w",
                "joint.joint_net.2.weight",
                "preprocessor.featurizer.fb"
            ]
        );
        assert!(out.iter().all(|(_, t)| t.dtype() == DType::F32));
    }

    #[test]
    fn a_joint_of_another_width_or_a_stray_prompt_projector_is_refused() {
        let narrow = vec![(
            "joint.joint_net.2.weight".to_owned(),
            t(&[9, 4], DType::F32),
        )];
        assert!(native_tensors(&NEMOTRON_EN, narrow).is_err());
        let prompted = vec![
            (
                "joint.joint_net.2.weight".to_owned(),
                t(&[1025, 4], DType::F32),
            ),
            ("prompt_kernel.0.weight".to_owned(), t(&[2], DType::F32)),
        ];
        assert!(native_tensors(&NEMOTRON_EN, prompted).is_err());
        let integer = vec![("encoder.ids".to_owned(), t(&[2], DType::I64))];
        assert!(native_tensors(&NEMOTRON_EN, integer).is_err());
    }

    /// A three-token RNNT, the shape of `nemo_tiny.ckpt`.
    const TINY: Checkpoint = Checkpoint {
        family: Family::Streaming,
        sha256: "",
        model: "tiny",
        source: "acme/tiny",
        config: r#"{"decoder": {"vocab_size": 3}, "decoding": {"durations": []}, "model": "tiny"}"#,
    };
    const TINY_CKPT: &[u8] = include_bytes!("../../tests/fixtures/pickle/nemo_tiny.ckpt");

    /// A SentencePiece `ModelProto` holding `pieces`, its wire bytes written out by hand
    /// (sentencepiece_model.proto: `pieces` = 1, and in each piece `piece` = 1, `score` = 2),
    /// then a `trainer_spec` (2) the reader must skip. Every length is under 128 bytes.
    fn tokenizer_model(pieces: &[&str]) -> Vec<u8> {
        let mut out = Vec::new();
        for (i, piece) in pieces.iter().enumerate() {
            let mut inner = vec![0x0a, u8::try_from(piece.len()).unwrap()];
            inner.extend_from_slice(piece.as_bytes());
            inner.push(0x15);
            inner.extend_from_slice(&(-(i as f32)).to_le_bytes());
            out.extend([0x0a, u8::try_from(inner.len()).unwrap()]);
            out.extend(inner);
        }
        out.extend([0x12, 0x02, 0x08, 0x01]);
        out
    }

    /// A `.nemo` in `dir` holding `members` (name, bytes), as NeMo writes them under `./`.
    fn archive(dir: &Path, members: &[(&str, &[u8])]) -> std::path::PathBuf {
        let path = dir.join("tiny.nemo");
        let mut builder = tar::Builder::new(std::fs::File::create(&path).unwrap());
        for (name, bytes) in members {
            let mut header = tar::Header::new_gnu();
            header.set_size(bytes.len() as u64);
            header.set_mode(0o644);
            header.set_cksum();
            builder.append_data(&mut header, name, *bytes).unwrap();
        }
        builder.finish().unwrap();
        path
    }

    fn tiny_archive(dir: &Path) -> std::path::PathBuf {
        let tokenizer = tokenizer_model(&["<unk>", "\u{2581}a", "b"]);
        archive(
            dir,
            &[
                ("./1a_tokenizer.model", &tokenizer),
                ("./1a_vocab.txt", b"##a\nb\n"),
                ("./model_config.yaml", b"sample_rate: 16000\n"),
                ("./model_weights.ckpt", TINY_CKPT),
            ],
        )
    }

    #[test]
    fn the_vocabulary_is_the_pieces_in_id_order_then_the_blank() {
        let dir = tempfile::tempdir().unwrap();
        let source = tiny_archive(dir.path());
        let target = dir.path().join("vocab.txt");
        vocab_from(&TINY, &source, &target).unwrap();
        assert_eq!(
            std::fs::read_to_string(&target).unwrap(),
            "<unk> 0\n\u{2581}a 1\nb 2\n<blk> 3\n"
        );
    }

    #[test]
    fn a_tokenizer_of_another_size_is_refused() {
        let dir = tempfile::tempdir().unwrap();
        let one = tokenizer_model(&["<unk>"]);
        let source = archive(dir.path(), &[("./x_tokenizer.model", &one)]);
        let err = vocab_from(&TINY, &source, &dir.path().join("v")).unwrap_err();
        assert!(err.to_string().contains("1 pieces, the model 3"), "{err}");
    }

    #[test]
    fn two_members_with_the_suffix_or_none_are_refused() {
        let dir = tempfile::tempdir().unwrap();
        let two = archive(
            dir.path(),
            &[
                ("./a_tokenizer.model", &tokenizer_model(&["x"])),
                ("./b_tokenizer.model", &tokenizer_model(&["y"])),
            ],
        );
        let err = vocab_from(&TINY, &two, &dir.path().join("v")).unwrap_err();
        assert!(err.to_string().contains("more than one member"), "{err}");
        let none = archive(dir.path(), &[("./model_config.yaml", b"a: 1\n")]);
        let err = weights_from(&TINY, &none, &dir.path().join("w")).unwrap_err();
        assert!(err.to_string().contains("no member ends with"), "{err}");
    }

    #[test]
    fn the_weights_are_the_runtime_tensors_as_f32_with_the_exporter_metadata() {
        let dir = tempfile::tempdir().unwrap();
        let source = tiny_archive(dir.path());
        let target = dir.path().join("model.safetensors");
        weights_from(&TINY, &source, &target).unwrap();
        assert!(
            !target.with_extension("ckpt").exists(),
            "the pickle is removed"
        );
        let bytes = std::fs::read(&target).unwrap();
        let (_, meta) = safetensors::SafeTensors::read_metadata(&bytes).unwrap();
        let info = meta.metadata().as_ref().unwrap();
        assert_eq!(info["format"], "scriptrs-native");
        assert_eq!(info["format_version"], "2");
        assert_eq!(info["model"], "tiny");
        assert_eq!(info["config"], TINY.config);
        let file = safetensors::SafeTensors::deserialize(&bytes).unwrap();
        let mut names: Vec<String> = file.names().into_iter().map(str::to_owned).collect();
        names.sort();
        assert_eq!(
            names,
            [
                "decoder.prediction.embed.weight",
                "encoder.layers.0.norm.weight",
                "encoder.layers.0.scale",
                "joint.joint_net.2.weight",
                "preprocessor.featurizer.fb",
            ]
        );
        for name in &names {
            assert_eq!(
                file.tensor(name).unwrap().dtype(),
                safetensors::Dtype::F32,
                "{name}"
            );
        }
    }

    #[test]
    fn a_gzipped_archive_converts_to_the_same_files_as_a_plain_one() {
        use std::io::Write as _;

        let dir = tempfile::tempdir().unwrap();
        let plain = tiny_archive(dir.path());
        let gzipped = dir.path().join("tiny.nemo.gz");
        let mut encoder = flate2::write::GzEncoder::new(
            std::fs::File::create(&gzipped).unwrap(),
            flate2::Compression::default(),
        );
        encoder.write_all(&std::fs::read(&plain).unwrap()).unwrap();
        encoder.finish().unwrap();
        for (name, source) in [("plain", &plain), ("gzipped", &gzipped)] {
            vocab_from(&TINY, source, &dir.path().join(format!("{name}.txt"))).unwrap();
            weights_from(&TINY, source, &dir.path().join(format!("{name}.st"))).unwrap();
        }
        for ext in ["txt", "st"] {
            assert_eq!(
                std::fs::read(dir.path().join(format!("plain.{ext}"))).unwrap(),
                std::fs::read(dir.path().join(format!("gzipped.{ext}"))).unwrap(),
                "{ext}"
            );
        }
    }

    #[test]
    fn the_weights_are_the_same_bytes_every_time() {
        let dir = tempfile::tempdir().unwrap();
        let source = tiny_archive(dir.path());
        let runs: Vec<Vec<u8>> = (0..4)
            .map(|i| {
                let target = dir.path().join(format!("model{i}.safetensors"));
                weights_from(&TINY, &source, &target).unwrap();
                std::fs::read(&target).unwrap()
            })
            .collect();
        assert!(
            runs.windows(2).all(|w| w[0] == w[1]),
            "the pin needs one byte sequence"
        );
    }

    #[test]
    fn an_unknown_checkpoint_is_refused_not_guessed() {
        let dir = tempfile::tempdir().unwrap();
        let err = streaming_vocab(
            &dir.path().join("x.nemo"),
            &"0".repeat(64),
            &dir.path().join("v"),
        )
        .unwrap_err();
        assert!(err.to_string().contains("no resolved config"), "{err}");
    }

    #[test]
    fn a_checkpoint_is_converted_only_as_its_own_family() {
        let dir = tempfile::tempdir().unwrap();
        let (nemotron, parakeet) = (NEMOTRON_EN.sha256, PARAKEET_TDT_CTC_110M.sha256);
        let target = dir.path().join("v");
        let source = dir.path().join("x.nemo");
        let err = tdt_vocab(&source, nemotron, &target).unwrap_err();
        assert!(err.to_string().contains("not a Tdt one"), "{err}");
        let err = streaming_weights(&source, parakeet, &target).unwrap_err();
        assert!(err.to_string().contains("not a Streaming one"), "{err}");
    }

    #[test]
    fn a_tdt_joint_has_the_duration_logits_after_the_blank() {
        let width = |rows: usize| {
            vec![(
                "joint.joint_net.2.weight".to_owned(),
                t(&[rows, 4], DType::F32),
            )]
        };
        assert!(native_tensors(&PARAKEET_TDT_CTC_110M, width(1024 + 1 + 5)).is_ok());
        // an RNNT joint's width is refused for a TDT, and the reverse
        assert!(native_tensors(&PARAKEET_TDT_CTC_110M, width(1024 + 1)).is_err());
        assert!(native_tensors(&NEMOTRON_EN, width(1024 + 1 + 5)).is_err());
    }

    #[test]
    fn the_110m_config_is_what_the_exporter_resolves_for_it() {
        let config: serde_json::Value = serde_json::from_str(PARAKEET_TDT_CTC_110M.config).unwrap();
        // the numbers scriptrs' `ParakeetDeployment::tdt_ctc_110m` checks, and the bias the
        // model has because NeMo's `use_bias` defaults to true
        assert_eq!(config["encoder"]["n_layers"], 17);
        assert_eq!(config["encoder"]["d_model"], 512);
        assert_eq!(config["encoder"]["feat_in"], 80);
        assert_eq!(config["preprocessor"]["features"], 80);
        assert_eq!(config["encoder"]["use_bias"], true);
        assert_eq!(config["decoder"]["pred_rnn_layers"], 1);
        assert_eq!(config["decoding"]["model_type"], "tdt");
        assert_eq!(config["joint"]["num_extra_outputs"], 5);
    }
}
