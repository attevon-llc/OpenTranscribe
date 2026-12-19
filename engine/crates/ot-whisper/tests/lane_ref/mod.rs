//! The host reference's attention, shared by the lane tests that check a captured decode.

use crate::common::{Loaded, TestResult, features, greedy_oracle};

/// The reference's alignment-head probabilities of `sequence` on input `i`,
/// `[positions][heads][frames]`.
///
/// # Errors
///
/// A missing fixture or a reference failure.
pub(crate) fn head_probs(loaded: &Loaded, i: usize, sequence: &[u32]) -> TestResult<Vec<f32>> {
    let oracle = greedy_oracle()?;
    let model = &loaded.model;
    let enc = model.encode(&features(oracle.sequences[i].input)?, None)?;
    let stages = model.teacher_forced(&model.cross_kv(&enc), sequence)?;
    let (n, frames) = (sequence.len(), model.dims().max_source_positions);
    let heads = &loaded.weights.manifest().alignment_heads;
    let mut probs = vec![0.0f32; n * heads.len() * frames];
    for (a, [layer, head]) in heads.iter().enumerate() {
        let attn = &stages[&format!("dec_cross_attn{layer}")];
        for p in 0..n {
            let src = (head * n + p) * frames;
            let dst = (p * heads.len() + a) * frames;
            probs[dst..dst + frames].copy_from_slice(&attn[src..src + frames]);
        }
    }
    Ok(probs)
}
