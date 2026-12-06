//! The span head's weights on the device: FP16 products, FP16 biases where the bias is filled
//! before an FP16 product (PyTorch's `addmm` order), FP32 biases where an FP32-output product's
//! epilogue adds them, and `out_project`'s first weight split by input half.

use std::sync::Arc;

use cudakit::cudarc::driver::{CudaSlice, CudaStream};
use half::f16;
use ot_nn::kernels::lstm::BiLstmWeights;

use crate::device::device_error;
use crate::error::EncoderError;
use crate::layout::span;
use crate::reference::gliner::lstm_weights;
use crate::weights::TensorSource;

/// A `Linear` of the head on the device: FP16 weight, its bias FP16 (filled before an FP16
/// product) or FP32 (the epilogue of an FP32-output product).
#[derive(Debug)]
pub(super) struct Linear {
    pub(super) w: CudaSlice<u16>,
    pub(super) b_half: Option<CudaSlice<u16>>,
    pub(super) b_float: Option<CudaSlice<f32>>,
    pub(super) outputs: usize,
    pub(super) inputs: usize,
}

/// The head's weights on the device.
#[derive(Debug)]
pub(super) struct HeadWeights {
    pub(super) lstm: BiLstmWeights,
    pub(super) start: [Linear; 2],
    pub(super) end: [Linear; 2],
    /// `out_project`'s first layer by input half (start, end), no bias.
    pub(super) out_halves: [Linear; 2],
    /// `out_project`'s first bias, FP32, added by `nspan_markerv0`.
    pub(super) out_bias: CudaSlice<f32>,
    pub(super) out: Linear,
    pub(super) prompt: [Linear; 2],
}

fn half_bits(values: &[f32]) -> Vec<u16> {
    values.iter().map(|v| f16::from_f32(*v).to_bits()).collect()
}

impl HeadWeights {
    pub(super) fn upload(
        stream: &Arc<CudaStream>,
        src: &dyn TensorSource,
    ) -> Result<Self, EncoderError> {
        let d = src.manifest().dims.hidden_size;
        let get = |name: &str| src.tensor_f32(name);
        let linear = |stage: &str, k: usize, float_bias: bool| -> Result<Linear, EncoderError> {
            let (w, b) = (get(&span::w(stage, k))?, get(&span::b(stage, k))?);
            let outputs = b.len();
            Ok(Linear {
                inputs: w.len() / outputs.max(1),
                outputs,
                w: stream.clone_htod(&half_bits(&w)).map_err(device_error)?,
                b_half: if float_bias {
                    None
                } else {
                    Some(stream.clone_htod(&half_bits(&b)).map_err(device_error)?)
                },
                b_float: if float_bias {
                    Some(stream.clone_htod(&b).map_err(device_error)?)
                } else {
                    None
                },
            })
        };
        let lstm_dir = |reverse: bool| -> Result<[Vec<f32>; 4], EncoderError> {
            let read = |part: &str| get(&span::lstm(reverse, part));
            let [w_ih, w_hh, b_ih, b_hh] = span::LSTM_PARTS;
            Ok([read(w_ih)?, read(w_hh)?, read(b_ih)?, read(b_hh)?])
        };
        let (fwd, rev) = (lstm_dir(false)?, lstm_dir(true)?);

        let lstm =
            BiLstmWeights::upload(stream, d, d / 2, [lstm_weights(&fwd), lstm_weights(&rev)])
                .map_err(device_error)?;
        let out_w0 = get(&span::w(span::OUT, 0))?;
        let halves = |second: bool| -> Result<Linear, EncoderError> {
            let part: Vec<f32> = out_w0
                .chunks_exact(2 * d)
                .flat_map(|row| if second { &row[d..] } else { &row[..d] }.iter().copied())
                .collect();
            Ok(Linear {
                outputs: part.len() / d.max(1),
                inputs: d,
                w: stream.clone_htod(&half_bits(&part)).map_err(device_error)?,
                b_half: None,
                b_float: None,
            })
        };
        Ok(Self {
            lstm,
            start: [
                linear(span::START, 0, false)?,
                linear(span::START, 1, false)?,
            ],
            end: [linear(span::END, 0, false)?, linear(span::END, 1, false)?],
            out_halves: [halves(false)?, halves(true)?],
            out_bias: stream
                .clone_htod(&get(&span::b(span::OUT, 0))?)
                .map_err(device_error)?,
            out: linear(span::OUT, 1, true)?,
            prompt: [
                linear(span::PROMPT, 0, false)?,
                linear(span::PROMPT, 1, true)?,
            ],
        })
    }
}
