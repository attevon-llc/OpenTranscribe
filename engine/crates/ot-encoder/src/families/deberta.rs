//! DeBERTa-v2/v3 on the device: GLiNER-PII's backbone.
//!
//! `modeling_deberta_v2.py` with GLiNER's configuration (`relative_attention`, `share_att_key`,
//! `pos_att_type = [p2c, c2p]`, `position_biased_input = false`, `norm_rel_ebd = layer_norm`,
//! no token types, no convolution) is the BERT block (`families::block`) with:
//!
//! - **Embeddings:** the word row only, `LN`, then multiplied by the mask
//!   (`DebertaV2Embeddings`): `nembed_ln` with no position table and `mask_padded`.
//! - **Attention:** `DisentangledSelfAttention`, unfused (`ot_nn::kernels::deberta`): per item
//!   and head the content, c2p and p2c score GEMMs, `nattn_deberta_rel` (the gathers at
//!   `make_log_bucket_position`'s indices, `1 / sqrt(3 · head_dim)`, the outer-product mask, the
//!   row softmax) and the `P · V` GEMM. The c2p and p2c operands are layer `k`'s
//!   `query_proj` / `key_proj` of the normalised relative embeddings, constants of the model
//!   computed at load (`crate::reference::relative::derived`).
//!
//! The score scratch grows with `items · heads · seq²`, so a pass runs its attention in chunks
//! of rows (`chunk_items`) through one scratch sized for the largest chunk; the chunks are
//! part of the program, so the host emulation checks their offsets.

use ot_nn::kernels::deberta::{DebertaScratch, MAX_SEQ};
use ot_nn::reference::deberta::{DebertaAttention, RelPositions};

use super::block::{self, Embedding};
use crate::config::Family;
use crate::graph::PassKey;
use crate::heads::device as head;
use crate::manifest::Manifest;
use crate::program::{Op, Precision, Region};
use crate::reference::relative::positions;

/// The disentangled scratch budget of one chunk, in bytes (scores and c2p/p2c in FP32,
/// probabilities in FP16, or FP32 in [`Precision::Fp32`]): 128 MiB, three rows of 512 tokens at 12 heads and 512 relative rows
/// (deberta-v3-small), 17 of 128.
pub(crate) const SCRATCH_BYTES: usize = 128 << 20;

/// Rows per attention chunk at `key` in `precision`: as many as [`SCRATCH_BYTES`] holds, at
/// least one, at most the pass's.
#[cfg(test)]
#[must_use]
pub(crate) fn chunk_items(
    manifest: &Manifest,
    key: PassKey,
    rel: RelPositions,
    precision: Precision,
) -> usize {
    chunk_items_within(manifest, key, (rel, precision), SCRATCH_BYTES)
}

fn chunk_items_within(
    manifest: &Manifest,
    key: PassKey,
    (rel, precision): (RelPositions, Precision),
    budget: usize,
) -> usize {
    let one = DebertaScratch::needs(DebertaAttention {
        batch: 1,
        seq: key.bucket,
        d: manifest.dims.hidden_size,
        head_dim: manifest.dims.head_dim(),
        positions: rel,
    });
    let probs = match precision {
        Precision::Fp16 => 2,
        Precision::Fp32 => 4,
    };
    let bytes = (4 + probs) * one[0] + 8 * one[1];
    (budget / bytes.max(1)).clamp(1, key.class)
}

/// Why `manifest` cannot run on the device, if it cannot.
///
/// # Errors
///
/// A message naming the first limit: the shared widths, a head width that is not a multiple of
/// 8 (the GEMM operands' 16-byte rows), relative rows not a multiple of 4 or rows longer than
/// the kernel's [`MAX_SEQ`], or the head's.
pub(crate) fn support(manifest: &Manifest) -> Result<(), String> {
    block::support_widths(manifest)?;
    let head_dim = manifest.dims.head_dim();
    if head_dim == 0 || !head_dim.is_multiple_of(8) {
        return Err(format!(
            "heads of {head_dim} (the unfused GEMMs take multiples of 8)"
        ));
    }
    let rel = rel_positions(manifest)?;
    if !(2 * rel.span()).is_multiple_of(4) {
        return Err(format!(
            "{} relative rows (a multiple of 4)",
            2 * rel.span()
        ));
    }
    if manifest.max_seq_length > MAX_SEQ {
        return Err(format!(
            "rows of {} tokens (the kernel takes {MAX_SEQ})",
            manifest.max_seq_length
        ));
    }
    head::support(manifest)
}

fn rel_positions(manifest: &Manifest) -> Result<RelPositions, String> {
    manifest
        .relative
        .and_then(positions)
        .ok_or_else(|| format!("{:?} has no disentangled attention", manifest.family))
}

/// The encoder operations of `manifest` at `key` in `precision`.
///
/// # Errors
///
/// A model that is not a DeBERTa-v2 with disentangled attention.
pub(crate) fn encoder(
    manifest: &Manifest,
    key: PassKey,
    precision: Precision,
) -> Result<Vec<Op>, String> {
    encoder_within(manifest, key, precision, SCRATCH_BYTES)
}

fn encoder_within(
    manifest: &Manifest,
    key: PassKey,
    precision: Precision,
    budget: usize,
) -> Result<Vec<Op>, String> {
    if manifest.family != Family::DebertaV2 {
        return Err(format!("{:?} is not a DeBERTa-v2", manifest.family));
    }
    let rel = rel_positions(manifest)?;
    let (d, head_dim) = (manifest.dims.hidden_size, manifest.dims.head_dim());
    let step = chunk_items_within(manifest, key, (rel, precision), budget);
    let attention = |layer: usize, qkv: Region, out: Region| {
        (0..key.class)
            .step_by(step)
            .map(|first| Op::Disentangled {
                qkv,
                out,
                d,
                head_dim,
                layer,
                positions: rel,
                first,
                items: step.min(key.class - first),
            })
            .collect()
    };
    let embedding = Embedding {
        pos_offset: 0,
        pad_position: None,
    };
    let mut ops = Vec::from(block::embed(manifest, key, embedding));
    ops.extend(block::layers(manifest, key, &attention));
    Ok(ops)
}

#[cfg(test)]
mod tests {
    use std::path::Path;

    use super::*;
    use crate::batch::TokenBatch;
    use crate::emulate::{Emulator, Precision};
    use crate::export::{ExportOptions, export_encoder};
    use crate::manifest::WeightDtype;
    use crate::program::{Executor, PassInputs, Program, Readback};
    use crate::weights::TensorSource;

    fn gliner_tiny() -> crate::export::Exported {
        let dir =
            Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/tiny-relpos/deberta-gliner");
        let options = ExportOptions {
            dtype: WeightDtype::F32,
            repository: Some("ot-encoder-fixtures/deberta-gliner".into()),
            revision: Some("relpos_refs.py".into()),
            license: "Apache-2.0".into(),
        };
        export_encoder(&dir, &options).unwrap()
    }

    /// The last hidden state of a pass whose attention runs in chunks under `budget`.
    fn hidden(src: &crate::export::Exported, key: PassKey, budget: usize) -> (Vec<f32>, usize) {
        let m = src.manifest();
        let mut ops = encoder_within(m, key, Precision::Fp32, budget).unwrap();
        let readback = head::ops(m, key, &mut ops).unwrap();
        let chunks = ops
            .iter()
            .filter(|op| matches!(op, Op::Disentangled { layer: 0, .. }))
            .count();
        let program = Program { key, ops, readback };
        let rows: Vec<Vec<u32>> = [11usize, 3, 14, 7]
            .iter()
            .enumerate()
            .map(|(r, &n)| (0..n).map(|t| 3 + ((r * 17 + t * 5) % 60) as u32).collect())
            .collect();
        let batch = TokenBatch::from_rows(&rows, None, 0).unwrap();
        let mut emulator = Emulator::new(src, Precision::Fp32, &[]).unwrap();
        emulator
            .upload(&PassInputs::new(&batch, 0..4, key, 0, false).unwrap())
            .unwrap();
        emulator.execute(&program, None).unwrap();
        let Readback::Tokens { x, .. } = program.readback else {
            panic!("a backbone reads tokens back");
        };
        (emulator.read(x).unwrap(), chunks)
    }

    #[test]
    fn chunked_attention_equals_the_whole_pass_at_once() {
        let src = gliner_tiny();
        let key = PassKey {
            class: 4,
            bucket: 64,
        };
        let rel = src.manifest().relative.and_then(positions).unwrap();
        let [scores, terms] = DebertaScratch::needs(DebertaAttention {
            batch: 1,
            seq: 64,
            d: 32,
            head_dim: 8,
            positions: rel,
        });
        let row = 8 * scores + 8 * terms;
        let (whole, n_whole) = hidden(&src, key, SCRATCH_BYTES);
        // Room for one row and a half: chunks of one row.
        let (chunked, n_chunked) = hidden(&src, key, row + row / 2);
        assert_eq!((n_whole, n_chunked), (1, 4));
        assert_eq!(whole, chunked, "a chunk wrote the wrong rows");
    }

    #[test]
    fn gliner_pii_runs_three_long_rows_or_seventeen_short_ones_per_chunk() {
        // deberta-v3-small: d 768, 12 heads of 64, 256 buckets (512 relative rows).
        let rel = RelPositions::DEBERTA_V3;
        let mut m = gliner_tiny().manifest().clone();
        m.dims.hidden_size = 768;
        m.dims.num_heads = 12;
        let at = |class, bucket| chunk_items(&m, PassKey { class, bucket }, rel, Precision::Fp16);
        assert_eq!(at(16, 512), 3);
        assert_eq!(at(64, 128), 17);
        assert_eq!(at(1, 512), 1);
        // FP32 probabilities: a third more bytes a row.
        let at32 = |class, bucket| chunk_items(&m, PassKey { class, bucket }, rel, Precision::Fp32);
        assert_eq!(at32(16, 512), 2);
        assert_eq!(at32(1, 512), 1);
    }
}
