//! The FP32 host reference of GLiNER's span model ([`crate::span`] states the computation):
//! the oracle the device path is judged against, run on the backbone of
//! [`super::bert::HostEncoder`] and the BiLSTM of `ot_nn::reference::lstm`.

use ot_nn::reference::head::sigmoid_one as sigmoid;
use ot_nn::reference::lstm::{LstmShape, Weights, bilstm};

use super::bert::HostEncoder;
use crate::error::EncoderError;
use crate::layout::span;
use crate::manifest::Manifest;
use crate::math::Math;
use crate::span::{SpanBackend, SpanBatch, SpanScores, span_head};
use crate::weights::{TensorSource, WeightsError};
use crate::{EncoderBackend, TokenBatch};

/// One `create_projection_layer`: `Linear`, ReLU, `Linear`.
#[derive(Debug, Clone)]
struct Mlp {
    w0: Vec<f32>,
    b0: Vec<f32>,
    w1: Vec<f32>,
    b1: Vec<f32>,
}

impl Mlp {
    fn read(src: &dyn TensorSource, stage: &str) -> Result<Self, WeightsError> {
        Ok(Self {
            w0: src.tensor_f32(&span::w(stage, 0))?,
            b0: src.tensor_f32(&span::b(stage, 0))?,
            w1: src.tensor_f32(&span::w(stage, 1))?,
            b1: src.tensor_f32(&span::b(stage, 1))?,
        })
    }

    /// `w1 · relu(w0 · x + b0) + b1` over rows of `inputs`.
    fn apply(&self, math: &Math, x: &[f32], inputs: usize) -> Result<Vec<f32>, EncoderError> {
        let hidden = relu(math.linear(x, inputs, &self.w0, Some(&self.b0))?);
        math.linear(&hidden, self.b0.len(), &self.w1, Some(&self.b1))
    }
}

fn relu(mut x: Vec<f32>) -> Vec<f32> {
    for v in &mut x {
        *v = v.max(0.0);
    }
    x
}

/// One LSTM direction's tensors, PyTorch's layout.
pub(crate) type LstmTensors = [Vec<f32>; 4];

/// One direction's tensors as `ot_nn`'s LSTM takes them.
pub(crate) fn lstm_weights(l: &LstmTensors) -> Weights<'_> {
    Weights {
        w_ih: &l[0],
        w_hh: &l[1],
        b_ih: &l[2],
        b_hh: &l[3],
    }
}

/// GLiNER's span model in `f32` host memory.
#[derive(Debug, Clone)]
pub struct HostSpan {
    encoder: HostEncoder,
    max_width: usize,
    class_token: u32,
    lstm: [LstmTensors; 2],
    start: Mlp,
    end: Mlp,
    /// `out_project`'s first weight split by input half: `[4d][d]` for the start, the end.
    out_w0: [Vec<f32>; 2],
    out: Mlp,
    prompt: Mlp,
}

impl HostSpan {
    /// Reads the backbone and the span head of `src`; the arithmetic is the oracle's.
    ///
    /// # Errors
    ///
    /// [`WeightsError`] for a tensor that cannot be read, or a manifest without a span head.
    pub fn new(src: &dyn TensorSource) -> Result<Self, WeightsError> {
        Self::with_math(src, Math::Exact)
    }

    /// [`Self::new`] on the arithmetic `math`.
    ///
    /// # Errors
    ///
    /// As [`Self::new`].
    pub(crate) fn with_math(src: &dyn TensorSource, math: Math) -> Result<Self, WeightsError> {
        let (max_width, class_token) =
            span_head(src.manifest()).map_err(|e| WeightsError::Mismatch(e.to_string()))?;
        let d = src.manifest().dims.hidden_size;
        let direction = |reverse: bool| -> Result<LstmTensors, WeightsError> {
            let read = |part: &str| src.tensor_f32(&span::lstm(reverse, part));
            let [w_ih, w_hh, b_ih, b_hh] = span::LSTM_PARTS;
            Ok([read(w_ih)?, read(w_hh)?, read(b_ih)?, read(b_hh)?])
        };
        let out = Mlp::read(src, span::OUT)?;
        let halves = |second: bool| -> Vec<f32> {
            out.w0
                .chunks_exact(2 * d)
                .flat_map(|row| if second { &row[d..] } else { &row[..d] }.iter().copied())
                .collect()
        };
        Ok(Self {
            max_width,
            class_token,
            lstm: [direction(false)?, direction(true)?],
            start: Mlp::read(src, span::START)?,
            end: Mlp::read(src, span::END)?,
            out_w0: [halves(false), halves(true)],
            prompt: Mlp::read(src, span::PROMPT)?,
            out,
            encoder: HostEncoder::with_math(src, math)?,
        })
    }

    /// The scores of one row from its last hidden state `x` (`[seq][d]`).
    fn row(&self, batch: &SpanBatch, r: usize, x: &[f32]) -> Result<SpanScores, EncoderError> {
        let math = self.encoder.math();
        let d = self.encoder.manifest().dims.hidden_size;
        let k_max = self.max_width;
        let row_words = batch.words().get(r).map_or(&[][..], Vec::as_slice);
        let n = row_words.len();
        let mut words = vec![0.0f32; n * d];
        for (w, t) in row_words.iter().enumerate() {
            if let Some(t) = t {
                words[w * d..(w + 1) * d].copy_from_slice(&x[t * d..(t + 1) * d]);
            }
        }
        let labels: Vec<f32> = batch
            .label_tokens(r, self.class_token)
            .iter()
            .flat_map(|&t| x[t * d..(t + 1) * d].iter().copied())
            .collect();
        let classes = labels.len() / d.max(1);
        let prompts = self.prompt.apply(math, &labels, d)?;

        let shape = LstmShape {
            batch: 1,
            steps: n,
            input: d,
            hidden: d / 2,
        };
        let lens = [u32::try_from(n).unwrap_or(u32::MAX)];
        let h = bilstm(
            &words,
            &lens,
            shape,
            lstm_weights(&self.lstm[0]),
            lstm_weights(&self.lstm[1]),
        );
        let start = math.linear(
            &relu(self.start.apply(math, &h, d)?),
            d,
            &self.out_w0[0],
            None,
        )?;
        let end = math.linear(
            &relu(self.end.apply(math, &h, d)?),
            d,
            &self.out_w0[1],
            None,
        )?;
        let wide = self.out.b0.len();
        // Every span `(s, k)` of the sentence as one row, so the head's two products are one
        // matrix each instead of one per span.
        let spans: Vec<(usize, usize)> = (0..n)
            .flat_map(|s| (0..k_max.min(n - s)).map(move |k| (s, k)))
            .collect();
        let mut hidden = Vec::with_capacity(spans.len() * wide);
        for &(s, k) in &spans {
            let e = s + k;
            hidden.extend(
                (0..wide)
                    .map(|j| (start[s * wide + j] + end[e * wide + j] + self.out.b0[j]).max(0.0)),
            );
        }
        let rep = math.linear(&hidden, wide, &self.out.w1, Some(&self.out.b1))?;
        let scores = math.linear(&rep, d, &prompts, None)?;
        let mut probs = vec![0.0f32; n * k_max * classes];
        for (&(s, k), row) in spans.iter().zip(scores.chunks_exact(classes.max(1))) {
            for (c, score) in row.iter().enumerate() {
                probs[(s * k_max + k) * classes + c] = sigmoid(*score);
            }
        }
        Ok(SpanScores {
            words: n,
            max_width: k_max,
            classes,
            probs,
        })
    }
}

impl SpanBackend for HostSpan {
    fn manifest(&self) -> &Manifest {
        self.encoder.manifest()
    }

    fn scores(&self, batch: &SpanBatch) -> Result<Vec<SpanScores>, EncoderError> {
        let tokens: &TokenBatch = batch.tokens();
        let hidden = self.encoder.hidden(tokens, None)?;
        let row = tokens.seq() * self.encoder.manifest().dims.hidden_size;
        (0..tokens.rows())
            .map(|r| self.row(batch, r, &hidden[r * row..(r + 1) * row]))
            .collect()
    }
}
