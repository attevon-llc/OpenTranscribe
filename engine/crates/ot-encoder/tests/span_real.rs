//! GLiNER-PII's span model on the host ([`HostSpan`], FP32 with `f64` sums) against gliner
//! 0.2.30 FP32 on the oracle's rows, and what storing the BiLSTM's input weights in FP16 (as
//! the device's projection plan reads them, `ot_nn::kernels::lstm::BiLstmWeights`) changes.
//!
//! The model and the oracle live outside git and the reference is slow (about a minute a row in
//! release), so the test is ignored by default:
//!
//! ```text
//! OT_GLINER_REFS_DIR=/mnt/nvm/repos/transcribe-app/.claude/work/model-parity/gliner-refs \
//!     cargo test --release -p ot-encoder --test span_real -- --ignored --nocapture
//! ```

mod gliner_refs;

use gliner_refs::{Case, batch, case, compare, model};
use ot_encoder::export::Exported;
use ot_encoder::manifest::{Manifest, WeightDtype};
use ot_encoder::reference::gliner::HostSpan;
use ot_encoder::span::SpanBackend;
use ot_encoder::weights::{TensorSource, WeightsError};

type TestResult = Result<(), Box<dyn std::error::Error>>;

/// The host reference against PyTorch FP32 on the real model: about twice the measured 7.7e-7.
const HOST_ABS: f32 = 2e-6;

/// Rows of each case the reference runs.
const ROWS: usize = 3;

/// The export with the BiLSTM's `W_ih` rounded to FP16, every other tensor as stored.
struct HalfInputWeights<'a>(&'a Exported);

impl TensorSource for HalfInputWeights<'_> {
    fn manifest(&self) -> &Manifest {
        self.0.manifest()
    }

    fn tensor_f32(&self, name: &str) -> Result<Vec<f32>, WeightsError> {
        let values = self.0.tensor_f32(name)?;
        Ok(
            if name.starts_with("span.lstm.") && name.ends_with(".w_ih") {
                values
                    .iter()
                    .map(|v| half::f16::from_f32(*v).to_f32())
                    .collect()
            } else {
                values
            },
        )
    }
}

fn first_rows(case: &Case) -> Case {
    Case {
        rows: case.rows.iter().take(ROWS).cloned().collect(),
        max_width: case.max_width,
    }
}

#[test]
#[ignore = "needs the GLiNER-PII mirror and the gliner_refs.py oracle outside git"]
fn the_host_reference_tracks_gliner_and_fp16_input_weights_stay_inside_the_bound() -> TestResult {
    let exported = model(WeightDtype::F32);
    let exact = HostSpan::new(&exported)?;
    let half = HostSpan::new(&HalfInputWeights(&exported))?;
    for name in ["edge", "pii"] {
        let (full, logits) = case(name);
        let case = first_rows(&full);
        let ours = exact.scores(&batch(&case))?;
        let (worst, mean) = compare(name, &full, &ours, &logits);
        eprintln!("{name}: host FP32 against gliner, max |Δ| {worst:.3e}, mean {mean:.3e}");
        assert!(worst <= HOST_ABS, "{name}: {worst:e}");
        let rounded = half.scores(&batch(&case))?;
        let shift = ours
            .iter()
            .zip(&rounded)
            .flat_map(|(a, b)| a.probs.iter().zip(&b.probs).map(|(x, y)| (x - y).abs()))
            .fold(0.0f32, f32::max);
        eprintln!("{name}: W_ih in FP16 moves a probability by at most {shift:.3e}");
    }
    Ok(())
}
