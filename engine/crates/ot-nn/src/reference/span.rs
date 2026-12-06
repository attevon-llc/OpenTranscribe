//! Host references of the `nspan` area (gliner 0.2.30 `modeling/utils.py`
//! `extract_first_word_embeddings` / `extract_prompt_features`, `modeling/span_rep.py`
//! `SpanMarkerV0`); the launchers are [`crate::kernels::span`].

/// The shape of one [`markerv0`] call.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct MarkerShape {
    /// Texts.
    pub rows: usize,
    /// Word slots per text (the longest text's words, or more).
    pub words: usize,
    /// Span widths per start word.
    pub max_width: usize,
    /// Columns: `out_project`'s first layer's width.
    pub wide: usize,
}

/// `out[r] = x[index[r]]` over rows of `d`; zeros for a negative index, NaNs for one past `x`
/// (as the kernel).
#[must_use]
pub fn first_subtoken(x: &[f32], index: &[i32], d: usize) -> Vec<f32> {
    let mut out = vec![0.0f32; index.len() * d];
    for (row, &i) in out.chunks_exact_mut(d.max(1)).zip(index) {
        if let Ok(i) = usize::try_from(i) {
            match x.get(i * d..(i + 1) * d) {
                Some(src) => row.copy_from_slice(src),
                None => row.fill(f32::NAN),
            }
        }
    }
    out
}

/// `relu(a[r][s] + b[r][s + k] + bias)` per span `(r, s, k)` with `s + k < lens[r]`, else 0,
/// summed in `f64`: `[rows · words · max_width, wide]`.
#[must_use]
pub fn markerv0(a: &[f32], b: &[f32], bias: &[f32], lens: &[u32], shape: MarkerShape) -> Vec<f32> {
    let MarkerShape {
        rows,
        words,
        max_width,
        wide,
    } = shape;
    let mut out = vec![0.0f32; rows * words * max_width * wide];
    for (r, &len) in lens.iter().enumerate().take(rows) {
        let len = (len as usize).min(words);
        for s in 0..len {
            for k in 0..max_width.min(len - s) {
                let at = ((r * words + s) * max_width + k) * wide;
                let (start, end) = ((r * words + s) * wide, (r * words + s + k) * wide);
                for j in 0..wide {
                    let v = f64::from(a[start + j]) + f64::from(b[end + j]) + f64::from(bias[j]);
                    out[at + j] = v.max(0.0) as f32;
                }
            }
        }
    }
    out
}
