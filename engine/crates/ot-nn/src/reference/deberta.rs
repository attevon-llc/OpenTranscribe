//! Host reference of `nattn_deberta_rel` and of DeBERTa-v2's unfused disentangled attention
//! (transformers 5.10.4 `models/deberta_v2/modeling_deberta_v2.py`, `DisentangledSelfAttention`
//! with `relative_attention`, `pos_att_type = [p2c, c2p]` and `share_att_key`, as
//! `deberta-v3-small` under GLiNER-PII).
//!
//! Per item and head, with `r(i, j) = make_log_bucket_position(i - j)` and
//! `c(i, j) = clamp(r(i, j) + span, 0, 2·span - 1)`:
//!
//! ```text
//! score(i, j) = (q_i · k_j  +  q_i · pk_c(i,j)  +  k_j · pq_c'(i,j)) / sqrt(3 · head_dim)
//! ```
//!
//! where `pk = key_proj(rel_embeddings)` and `pq = query_proj(rel_embeddings)` (shared keys), the
//! first gather is c2p (`c2p_pos = clamp(relative_pos + att_span)`) and the second p2c, which
//! `transformers` gathers at `c'(i, j) = clamp(-r(j, i) + span)` from the key's row and then
//! transposes. `r` is odd, so `c'(i, j) = c(i, j)` and the kernel reads one index table
//! ([`RelPositions::index_table`]); `p2c_index` keeps the literal form and a test proves the
//! two equal. The mask is the outer product of the key mask with itself
//! (`DebertaV2Encoder.get_attention_mask`), filled with `finfo.min` before the softmax: a padded
//! query row therefore attends uniformly to every position, which the kernel reproduces.
//!
//! The unfused order the device runs ([`attention`]): three FP32-output GEMMs (`q·kᵀ`, `q·pkᵀ`,
//! `k·pqᵀ`), the gather-add with the mask and the row softmax ([`probabilities`], the kernel),
//! then the `P · V` GEMM.

use ot_whisper::reference::ops::{dot, softmax_inplace};

/// DeBERTa-v2's relative position settings: `position_buckets` and `max_relative_positions`
/// from the model config.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct RelPositions {
    /// `position_buckets` (0 when the config has none: no log bucketing).
    pub position_buckets: usize,
    /// `max_relative_positions` (the config's value, or `max_position_embeddings` when it is
    /// below 1).
    pub max_relative_positions: usize,
}

impl RelPositions {
    /// `deberta-v3-small` (GLiNER-PII's backbone): 256 buckets, 512 positions.
    pub const DEBERTA_V3: Self = Self {
        position_buckets: 256,
        max_relative_positions: 512,
    };

    /// `att_span`, the `pos_ebd_size` of `DisentangledSelfAttention`: the buckets when set,
    /// otherwise the maximum relative position. The relative embedding has `2 · span` rows.
    #[must_use]
    pub fn span(self) -> usize {
        if self.position_buckets > 0 {
            self.position_buckets
        } else {
            self.max_relative_positions
        }
    }

    /// `build_relative_position`'s entry for `rel = query - key`: `make_log_bucket_position`
    /// when both settings are positive, `rel` itself otherwise.
    ///
    /// `make_log_bucket_position` in FP32 (`torch.log`, `torch.ceil`); computed here in `f64`,
    /// which `tests/kernel_refs` checks equals PyTorch's for every `|rel| ≤ 2047` at
    /// [`Self::DEBERTA_V3`] and the tiny model's settings.
    #[must_use]
    pub fn bucket(self, rel: i64) -> i64 {
        let (size, max) = (self.position_buckets, self.max_relative_positions);
        if size == 0 || max == 0 {
            return rel;
        }
        let mid = (size / 2) as i64;
        if rel.abs() <= mid {
            return rel;
        }
        let ratio = (rel.abs() as f64 / mid as f64).ln() / ((max - 1) as f64 / mid as f64).ln();
        let log_pos = (ratio * (mid - 1) as f64).ceil() as i64 + mid;
        log_pos * rel.signum()
    }

    /// The c2p row index of `rel = query - key`: `clamp(bucket(rel) + span, 0, 2·span - 1)`.
    #[must_use]
    pub(crate) fn index(self, rel: i64) -> u32 {
        let span = self.span() as i64;
        // The clamp keeps it in 0..2·span, which a u32 holds for every model.
        (self.bucket(rel) + span).clamp(0, 2 * span - 1) as u32
    }

    /// The kernel's index table for `seq` positions: entry `i - j + seq - 1` is
    /// `Self::index` of `i - j` (`2·seq - 1` entries).
    #[must_use]
    pub fn index_table(self, seq: usize) -> Vec<u32> {
        let last = seq as i64 - 1;
        (-last..=last).map(|rel| self.index(rel)).collect()
    }
}

/// The p2c row index of query `i`, key `j` as `transformers` forms it: the key's row of
/// `k · pqᵀ` gathered at `clamp(-r(j, i) + span)`, then transposed.
#[cfg(test)]
#[must_use]
pub(crate) fn p2c_index(positions: RelPositions, query: usize, key: usize) -> u32 {
    let span = positions.span() as i64;
    let rel = key as i64 - query as i64;
    (-positions.bucket(rel) + span).clamp(0, 2 * span - 1) as u32
}

/// One call of `nattn_deberta_rel`: `batch` items, `heads` heads, `seq` positions, `span2` rows
/// of the relative terms, the score scale `1 / sqrt(3 · head_dim)`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct RelScores {
    /// Items.
    pub batch: usize,
    /// Heads per item.
    pub heads: usize,
    /// Positions per item, padding included.
    pub seq: usize,
    /// Columns of `c2p` and `p2c`: `2 · span`.
    pub span2: usize,
    /// `1 / sqrt(3 · head_dim)`.
    pub scale: f32,
}

impl RelScores {
    /// `1 / sqrt(3 · head_dim)` rounded to `f32` (`scaled_size_sqrt` with c2p and p2c).
    #[must_use]
    pub fn default_scale(head_dim: usize) -> f32 {
        (1.0 / (3.0 * head_dim as f64).sqrt()) as f32
    }
}

/// The kernel's output: attention probabilities `[batch][heads][seq][seq]` from the content
/// scores `[batch][heads][seq][seq]` (`q·kᵀ`), `c2p` and `p2c` (`[batch][heads][seq][span2]`,
/// `q·pkᵀ` by query row and `k·pqᵀ` by key row) and the index table.
///
/// Query `i` of an item of length `len` attends to keys `j < len` with
/// `f32((qk + c2p[i][c] + p2c[j][c]) · scale)`, `c = table[i - j + seq - 1]`; a query at or
/// past the length gets `1 / seq` everywhere, as `masked_fill(finfo.min)` makes it. The softmax
/// is `f64` ([`softmax_inplace`]).
///
/// # Panics
///
/// When a buffer does not match `shape` or `lens` has fewer than `batch` entries.
#[must_use]
pub fn probabilities(
    (scores, c2p, p2c): (&[f32], &[f32], &[f32]),
    table: &[u32],
    lens: &[u32],
    shape: RelScores,
) -> Vec<f32> {
    let RelScores {
        batch,
        heads,
        seq,
        span2,
        scale,
    } = shape;
    assert_eq!(scores.len(), batch * heads * seq * seq, "scores");
    assert_eq!(c2p.len(), batch * heads * seq * span2, "c2p");
    assert_eq!(p2c.len(), c2p.len(), "p2c");
    assert_eq!(table.len(), 2 * seq - 1, "index table");
    let mut out = vec![0.0f32; scores.len()];
    for (g, len) in lens.iter().enumerate().take(batch) {
        let valid = (*len as usize).min(seq);
        for h in 0..heads {
            let gh = g * heads + h;
            for i in 0..seq {
                let row = &mut out[(gh * seq + i) * seq..][..seq];
                if i >= valid {
                    row.fill((1.0 / seq as f64) as f32);
                    continue;
                }
                let mut logits: Vec<f32> = (0..valid)
                    .map(|j| {
                        let c = table[i + seq - 1 - j] as usize;
                        let sum = f64::from(scores[(gh * seq + i) * seq + j])
                            + f64::from(c2p[(gh * seq + i) * span2 + c])
                            + f64::from(p2c[(gh * seq + j) * span2 + c]);
                        (sum * f64::from(scale)) as f32
                    })
                    .collect();
                softmax_inplace(&mut logits);
                row[..valid].copy_from_slice(&logits);
            }
        }
    }
    out
}

/// One call of the unfused disentangled attention.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct DebertaAttention {
    /// Items.
    pub batch: usize,
    /// Positions per item, padding included.
    pub seq: usize,
    /// Model width, a multiple of `head_dim`.
    pub d: usize,
    /// Head width.
    pub head_dim: usize,
    /// The model's relative position settings.
    pub positions: RelPositions,
}

impl DebertaAttention {
    /// The scores' shape of this call.
    #[must_use]
    pub(crate) fn scores(self) -> RelScores {
        RelScores {
            batch: self.batch,
            heads: self.d / self.head_dim,
            seq: self.seq,
            span2: 2 * self.positions.span(),
            scale: RelScores::default_scale(self.head_dim),
        }
    }
}

/// The three FP32 GEMM outputs the kernel reads, `(q·kᵀ, q·pkᵀ, k·pqᵀ)`, in the kernel's
/// layouts, each dot in `f64` rounded to `f32` as an FP32-output GEMM stores it.
///
/// # Panics
///
/// When `qkv` is not `[batch · seq, 3d]` or `pos_q` / `pos_k` are not `[2·span, d]`.
#[must_use]
pub(crate) fn terms(
    qkv: &[f32],
    (pos_q, pos_k): (&[f32], &[f32]),
    shape: DebertaAttention,
) -> (Vec<f32>, Vec<f32>, Vec<f32>) {
    let DebertaAttention {
        batch,
        seq,
        d,
        head_dim,
        ..
    } = shape;
    let RelScores { heads, span2, .. } = shape.scores();
    assert_eq!(qkv.len(), batch * seq * 3 * d, "qkv");
    assert_eq!(pos_q.len(), span2 * d, "pos_q");
    assert_eq!(pos_k.len(), span2 * d, "pos_k");
    let head = |row: usize, part: usize, h: usize| {
        &qkv[row * 3 * d + part * d + h * head_dim..][..head_dim]
    };
    let pq = |row: usize, h: usize| &pos_q[row * d + h * head_dim..][..head_dim];
    let pk = |row: usize, h: usize| &pos_k[row * d + h * head_dim..][..head_dim];
    let mut scores = vec![0.0f32; batch * heads * seq * seq];
    let mut c2p = vec![0.0f32; batch * heads * seq * span2];
    let mut p2c = vec![0.0f32; c2p.len()];
    for g in 0..batch {
        for h in 0..heads {
            let gh = g * heads + h;
            for i in 0..seq {
                let (q, k) = (head(g * seq + i, 0, h), head(g * seq + i, 1, h));
                for j in 0..seq {
                    scores[(gh * seq + i) * seq + j] = dot(q, head(g * seq + j, 1, h)) as f32;
                }
                for r in 0..span2 {
                    c2p[(gh * seq + i) * span2 + r] = dot(q, pk(r, h)) as f32;
                    p2c[(gh * seq + i) * span2 + r] = dot(k, pq(r, h)) as f32;
                }
            }
        }
    }
    (scores, c2p, p2c)
}

/// The disentangled attention of `qkv` (`[batch · seq, 3d]`, Q then K then V) with the
/// projected relative embeddings `pos_q = query_proj(rel)` and `pos_k = key_proj(rel)`
/// (`[2·span, d]`), as `[batch · seq, d]` (the context before the output projection): the
/// `terms`, the [`probabilities`] and `P · V` in `f64`, rounded to `f32`.
///
/// # Panics
///
/// As `terms`.
#[must_use]
pub fn attention(
    qkv: &[f32],
    (pos_q, pos_k): (&[f32], &[f32]),
    lens: &[u32],
    shape: DebertaAttention,
) -> Vec<f32> {
    let DebertaAttention {
        batch,
        seq,
        d,
        head_dim,
        positions,
    } = shape;
    let rel = shape.scores();
    let (scores, c2p, p2c) = terms(qkv, (pos_q, pos_k), shape);
    let probs = probabilities(
        (&scores, &c2p, &p2c),
        &positions.index_table(seq),
        lens,
        rel,
    );
    let mut out = vec![0.0f32; batch * seq * d];
    let mut acc = vec![0.0f64; head_dim];
    for g in 0..batch {
        for h in 0..rel.heads {
            for i in 0..seq {
                let p = &probs[((g * rel.heads + h) * seq + i) * seq..][..seq];
                acc.fill(0.0);
                for (j, pj) in p.iter().enumerate() {
                    let v = &qkv[(g * seq + j) * 3 * d + 2 * d + h * head_dim..][..head_dim];
                    for (a, x) in acc.iter_mut().zip(v) {
                        *a += f64::from(*pj) * f64::from(*x);
                    }
                }
                let dst = &mut out[(g * seq + i) * d + h * head_dim..][..head_dim];
                for (y, a) in dst.iter_mut().zip(&acc) {
                    *y = *a as f32;
                }
            }
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::{RelPositions, p2c_index};

    #[test]
    fn buckets_are_linear_to_half_the_buckets_then_logarithmic() {
        let p = RelPositions::DEBERTA_V3;
        assert_eq!(p.span(), 256);
        for rel in -128..=128 {
            assert_eq!(p.bucket(rel), rel);
        }
        // ceil(log(129 / 128) / log(511 / 128) · 127) + 128 = 129.
        assert_eq!(p.bucket(129), 129);
        assert_eq!(p.bucket(-511), -255);
        assert_eq!(p.index(0), 256);
        assert_eq!(p.index(-511), 1);
        // Without buckets the position is the distance, clamped into the 2·span rows.
        let plain = RelPositions {
            position_buckets: 0,
            max_relative_positions: 4,
        };
        assert_eq!(plain.bucket(9), 9);
        assert_eq!(plain.index(9), 7);
        assert_eq!(plain.index(-9), 0);
    }

    #[test]
    fn the_p2c_index_equals_the_c2p_index_because_buckets_are_odd() {
        // Why the kernel reads one table for both gathers.
        for positions in [
            RelPositions::DEBERTA_V3,
            RelPositions {
                position_buckets: 16,
                max_relative_positions: 64,
            },
        ] {
            let seq = 600;
            let table = positions.index_table(seq);
            for i in (0..seq).step_by(7) {
                for j in (0..seq).step_by(5) {
                    assert_eq!(
                        p2c_index(positions, i, j),
                        table[i + seq - 1 - j],
                        "{i} {j}"
                    );
                }
            }
        }
    }
}
