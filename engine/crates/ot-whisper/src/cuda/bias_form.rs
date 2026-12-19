//! Which form a biased linear layer of a [`super::DeviceModel`] runs in: the bias in the cuBLASLt
//! epilogue (GPU speed plan W3), or the form it replaced, the bias written into `y` by
//! `wenc_fill_bias` and the product accumulated onto it with β = 1 under the product's own
//! algorithm (PyTorch's `addmm`).
//!
//! **Why it is measured per product.** cuBLASLt does not say that an algorithm's epilogue variant
//! adds a bias the way its β·C path adds C. `cublasLtEpilogue_t` says of `CUBLASLT_EPILOGUE_BIAS`
//! only that the bias "is broadcast to all columns and added before applying the final
//! postprocessing", and "Results reproducibility" promises the same bits for the same routine run
//! again, not for two matmul descriptors (cuBLAS 13.x, <https://docs.nvidia.com/cuda/cublas/>).
//! Measured on an RTX 3080 Ti (2026-12-12, `bias_epilogue_matches_fill_and_accumulate`): turbo's
//! decoder qkv product `[3840x1280]` under cuBLASLt algorithm 31 (tile 15, stages 17, no split-K)
//! gives FP16 outputs one unit in the last place apart (1 to 6 values per batch of 8 to 40 rows)
//! with the epilogue and with fill + β = 1 under that same algorithm, while turbo's other
//! products, split-K ones included, are bit-equal. The algorithm is not the cause, so keeping
//! it ([`super::invariant`]) cannot be the whole rule.
//!
//! **The rule.** The first time a product key with a bias is met, `probe` runs both forms on
//! the layer's weight at `probe_rows` rows. The bias of the probe is minus the first row of the
//! bare product, so every output of that row sits at the edge of cancellation: `acc + b` keeps
//! only the accumulator's bits below FP16, which an epilogue that adds in another order or
//! precision rounds differently. The other rows see the same bias over other inputs. The key
//! keeps the epilogue only when every bit is equal; otherwise it runs the fill form, so its
//! output is the one the model had before the epilogue existed. The probe synchronises the
//! stream, so, like tuning, every key must be met before a graph capture: the lane's and the
//! encoder's eager runs do that.

use cudakit::cudarc::driver::CudaView;
use cudakit::{Gpu, MatmulPlan, Scale};
use half::f16;

use super::DeviceError;
use super::rows::{RowSets, Site};
use crate::kernels::enc::EncoderGlue;

/// Most rows a probe runs at: one cuBLASLt row tile and more, few enough that the probe's buffers
/// stay small beside a lane.
const PROBE_MAX_ROWS: usize = 64;

/// How a biased product runs.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BiasForm {
    /// The bias in the cuBLASLt epilogue, β = 0: one launch.
    Epilogue,
    /// `wenc_fill_bias`, then the bare product with β = 1: what the epilogue form did not match.
    Fill,
}

/// The rows a `site` probe runs at: the largest row count the site plans that is at most
/// `PROBE_MAX_ROWS` (64), else its smallest. The product key's algorithm is accepted at every row
/// count of the site ([`super::invariant`]), so either is one it runs at.
#[must_use]
pub(crate) fn probe_rows(rows: &RowSets, site: Site) -> Option<usize> {
    let check = rows.check(site);
    check
        .iter()
        .copied()
        .filter(|r| *r <= PROBE_MAX_ROWS)
        .max()
        .or_else(|| check.iter().copied().min())
}

/// The seed of the probe's inputs.
const PROBE_SEED: u64 = 0x9E37_79B9_7F4A_7C15;

/// `n` FP16 inputs in [-0.5, 0.5), the same on every run.
fn probe_inputs(n: usize) -> Vec<u16> {
    seeded_f16(n, PROBE_SEED, 0.5)
}

/// `n` FP16 values in `[-scale, scale)`, the same for the same `seed` (SplitMix64).
#[must_use]
pub fn seeded_f16(n: usize, seed: u64, scale: f32) -> Vec<u16> {
    let mut state = seed;
    (0..n)
        .map(|_| {
            state = state.wrapping_add(0x9E37_79B9_7F4A_7C15);
            let mut z = state;
            z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
            z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
            z ^= z >> 31;
            let unit = (z >> 40) as f32 / (1u64 << 24) as f32;
            f16::from_f32((unit * 2.0 - 1.0) * scale).to_bits()
        })
        .collect()
}

/// Minus each FP16 value: the sign bit flipped, exact.
fn negated(values: &[u16]) -> Vec<u16> {
    values.iter().map(|b| b ^ 0x8000).collect()
}

/// The two plans a probe compares and the layer they run: the epilogue product and the bare one,
/// each at `rows` rows, over weight `w` `[n][k]`.
#[derive(Debug, Clone, Copy)]
pub(crate) struct ProbeProducts<'a> {
    /// The product with the bias in its epilogue.
    pub epilogue: &'a MatmulPlan,
    /// The same product without it, the algorithm of its own key.
    pub bare: &'a MatmulPlan,
    /// The layer's weight.
    pub w: &'a CudaView<'a, u16>,
    /// Rows, outputs and inputs.
    pub rows: usize,
    /// Outputs `n`.
    pub outputs: usize,
    /// Inputs `k`.
    pub inputs: usize,
}

/// The form a product runs in: [`BiasForm::Epilogue`] when the epilogue product's output is bit
/// for bit the fill + β = 1 form's on the probe (module docs), else [`BiasForm::Fill`].
///
/// # Errors
///
/// The driver's or cudakit's error; during a graph capture the copy home fails.
pub(crate) fn probe(
    gpu: &Gpu,
    glue: &EncoderGlue,
    p: ProbeProducts<'_>,
) -> Result<BiasForm, DeviceError> {
    let stream = gpu.stream();
    let (rows, n) = (p.rows, p.outputs);
    let x = stream.clone_htod(&probe_inputs(rows * p.inputs))?;
    let mut filled = stream.alloc_zeros::<u16>(rows * n)?;
    gpu.matmul(p.bare, Scale::OVERWRITE, &x, p.w, &mut filled)?;
    let first = stream.clone_dtoh(&filled.slice(..n))?;
    let bias = stream.clone_htod(&negated(&first))?;
    glue.fill_bias(stream, &mut filled.as_view_mut(), &bias.as_view(), n)?;
    gpu.matmul(p.bare, Scale::ACCUMULATE, &x, p.w, &mut filled)?;
    let mut fused = stream.alloc_zeros::<u16>(rows * n)?;
    gpu.matmul_bias(p.epilogue, Scale::OVERWRITE, &x, p.w, &bias, &mut fused)?;
    let equal = stream.clone_dtoh(&filled)? == stream.clone_dtoh(&fused)?;
    Ok(if equal {
        BiasForm::Epilogue
    } else {
        BiasForm::Fill
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::manifest::Dims;

    fn turbo() -> Dims {
        Dims {
            num_mel_bins: 128,
            vocab_size: 51_866,
            d_model: 1280,
            encoder_layers: 32,
            encoder_attention_heads: 20,
            encoder_ffn_dim: 5120,
            decoder_layers: 4,
            decoder_attention_heads: 20,
            decoder_ffn_dim: 5120,
            max_source_positions: 1500,
            max_target_positions: 448,
        }
    }

    #[test]
    fn a_probe_runs_at_most_one_tile_of_decoder_rows_and_one_encoder_window() {
        let rows = RowSets::bounded(&turbo());
        let decoder = probe_rows(&rows, Site::Decoder).unwrap_or(0);
        assert!(decoder > 1 && decoder <= PROBE_MAX_ROWS, "{decoder}");
        assert!(rows.check(Site::Decoder).contains(&decoder));
        assert_eq!(probe_rows(&rows, Site::Encoder), Some(1500));
    }

    #[test]
    fn the_probe_bias_cancels_its_first_row_exactly() {
        let values = probe_inputs(4096);
        assert_eq!(values, probe_inputs(4096), "the same inputs every run");
        assert!(
            values
                .iter()
                .all(|b| f16::from_bits(*b).to_f32().abs() <= 0.5)
        );
        for (v, m) in values.iter().zip(negated(&values)) {
            let (v, m) = (f16::from_bits(*v).to_f32(), f16::from_bits(m).to_f32());
            assert_eq!(v + m, 0.0);
        }
    }
}
