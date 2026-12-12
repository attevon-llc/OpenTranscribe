//! Silero's weights read from the model's own ONNX protobuf: the initializers by name and shape,
//! the LSTM's gates reordered from ONNX's `iofc` to PyTorch's `ifco`, the convolutions to the
//! unfolded layout, and a refusal of any non-finite value.

use prost::Message;

use super::stft::Stft;
use super::{BINS, CONVS, Conv, FILTER, GATES, HIDDEN, KERNEL, TILE, Weights};

/// The parts of `onnx.proto` the weights need (field numbers from
/// <https://github.com/onnx/onnx/blob/v1.17.0/onnx/onnx.proto>), declared for `prost`: any other
/// field of the file is skipped by the decoder.
pub(super) mod onnx {
    /// `ModelProto`.
    #[derive(Clone, PartialEq, prost::Message)]
    pub(crate) struct Model {
        /// `graph`.
        #[prost(message, optional, tag = "7")]
        pub graph: Option<Graph>,
    }

    /// `GraphProto`.
    #[derive(Clone, PartialEq, prost::Message)]
    pub(crate) struct Graph {
        /// `initializer`: the weights.
        #[prost(message, repeated, tag = "5")]
        pub initializer: Vec<Tensor>,
    }

    /// `TensorProto`.
    #[derive(Clone, PartialEq, prost::Message)]
    pub(crate) struct Tensor {
        /// `dims`.
        #[prost(int64, repeated, tag = "1")]
        pub dims: Vec<i64>,
        /// `data_type`; 1 is FLOAT.
        #[prost(int32, tag = "2")]
        pub data_type: i32,
        /// `float_data`, used when `raw_data` is empty.
        #[prost(float, repeated, tag = "4")]
        pub float_data: Vec<f32>,
        /// `name`.
        #[prost(string, tag = "8")]
        pub name: String,
        /// `raw_data`: little-endian values.
        #[prost(bytes = "vec", tag = "9")]
        pub raw_data: Vec<u8>,
    }
}

/// `TensorProto.DataType.FLOAT`.
pub(super) const ONNX_FLOAT: i32 = 1;

/// The float initializer `name`, checked against `shape`.
fn tensor(initializers: &[onnx::Tensor], name: &str, shape: &[usize]) -> Result<Vec<f32>, String> {
    let init = initializers
        .iter()
        .find(|t| t.name == name)
        .ok_or_else(|| format!("initializer {name:?} is missing"))?;
    let dims: Vec<usize> = init
        .dims
        .iter()
        .map(|d| usize::try_from(*d).unwrap_or(usize::MAX))
        .collect();
    if init.data_type != ONNX_FLOAT || dims != shape {
        return Err(format!(
            "initializer {name:?} is type {} {dims:?}, expected FLOAT {shape:?}",
            init.data_type
        ));
    }
    let values: Vec<f32> = if init.raw_data.is_empty() {
        init.float_data.clone()
    } else {
        init.raw_data
            .as_chunks::<4>()
            .0
            .iter()
            .map(|b| f32::from_le_bytes(*b))
            .collect()
    };
    if values.len() != shape.iter().product::<usize>() {
        return Err(format!(
            "initializer {name:?} holds {} values",
            values.len()
        ));
    }
    Ok(values)
}

/// ONNX's LSTM stacks its gates input, output, forget, cell (`iofc`); PyTorch, and the code
/// below, input, forget, cell, output. `rows` is one weight row, or one value, per gate unit.
fn torch_gate_order(onnx: &[f32], per_gate: usize) -> Vec<f32> {
    let gate = |g: usize| &onnx[g * per_gate..(g + 1) * per_gate];
    [gate(0), gate(2), gate(3), gate(1)].concat()
}

impl Weights {
    pub(super) fn read(init: &[onnx::Tensor]) -> Result<Self, String> {
        let conv = |index: usize| -> Result<Conv, String> {
            let (inputs, outputs, stride) = CONVS[index];
            let prefix = format!("encoder.conv_layers.{index}");
            let weight = tensor(
                init,
                &format!("{prefix}.weight"),
                &[outputs, inputs, KERNEL],
            )?;
            let bias = tensor(init, &format!("{prefix}.bias"), &[outputs])?;
            // PyTorch's `[out, in, tap]` becomes `[out, tap, in]`.
            let mut reordered = vec![0.0; weight.len()];
            for out in 0..outputs {
                for input in 0..inputs {
                    for tap in 0..KERNEL {
                        reordered[(out * KERNEL + tap) * inputs + input] =
                            weight[(out * inputs + input) * KERNEL + tap];
                    }
                }
            }
            Ok(Conv {
                inputs,
                outputs,
                stride,
                weight: reordered,
                bias,
            })
        };
        let convs = [conv(0)?, conv(1)?, conv(2)?, conv(3)?];

        // The LSTM's own initializers carry no names: `onnx::LSTM_<n>` are `W`, `R` and `B` of
        // the one LSTM node, in that order of `n`.
        let lstm = |n: usize, shape: &[usize]| tensor(init, &format!("onnx::LSTM_{n}"), shape);
        let w = torch_gate_order(&lstm(209, &[1, GATES, HIDDEN])?, HIDDEN * HIDDEN);
        let r = torch_gate_order(&lstm(210, &[1, GATES, HIDDEN])?, HIDDEN * HIDDEN);
        // `B` is the input bias then the recurrent bias, each `iofc`; PyTorch adds them.
        let b = lstm(211, &[1, 2 * GATES])?;
        let (wb, rb) = b.split_at(GATES);
        let gate_bias: Vec<f32> = torch_gate_order(wb, HIDDEN)
            .iter()
            .zip(torch_gate_order(rb, HIDDEN))
            .map(|(a, b)| a + b)
            .collect();

        // `[GATES / TILE, HIDDEN, TILE]`: each tile of gates streams its weights in one run.
        let mut recurrent_tiles = vec![0.0; r.len()];
        for gate in 0..GATES {
            for unit in 0..HIDDEN {
                recurrent_tiles[((gate / TILE) * HIDDEN + unit) * TILE + gate % TILE] =
                    r[gate * HIDDEN + unit];
            }
        }
        let head_bias = tensor(init, "decoder.conv1d.bias", &[1])?
            .first()
            .copied()
            .unwrap_or(f32::NAN);
        let basis = tensor(
            init,
            "encoder.feature_extractor.forward_basis_buffer",
            &[2 * BINS, 1, FILTER],
        )?;
        let weights = Self {
            stft: Stft::from_basis(&basis)?,
            convs,
            input_gates: w,
            gate_bias,
            recurrent_tiles,
            head: tensor(init, "decoder.conv1d.weight", &[1, HIDDEN, 1])?,
            head_bias,
        };
        weights.check_finite()?;
        Ok(weights)
    }

    /// A NaN or infinite coefficient makes every probability NaN, which reads as "no speech".
    fn check_finite(&self) -> Result<(), String> {
        let convs = self
            .convs
            .iter()
            .flat_map(|conv| [&conv.weight, &conv.bias]);
        let finite = [
            &self.stft.window,
            &self.input_gates,
            &self.gate_bias,
            &self.recurrent_tiles,
            &self.head,
        ]
        .into_iter()
        .chain(convs)
        .flatten()
        .chain([&self.head_bias])
        .all(|value| value.is_finite());
        if finite {
            Ok(())
        } else {
            Err("the weights hold a non-finite value".to_owned())
        }
    }
}

/// The graph initializers of an ONNX model.
pub(super) fn initializers(bytes: &[u8]) -> Result<Vec<onnx::Tensor>, String> {
    let model = onnx::Model::decode(bytes).map_err(|e| format!("not an ONNX model: {e}"))?;
    let graph = model.graph.ok_or("the ONNX model has no graph")?;
    Ok(graph.initializer)
}

#[cfg(test)]
mod tests {
    use super::super::SileroV6;
    use super::super::synthetic::synthetic_onnx;
    use super::torch_gate_order;

    #[test]
    fn a_missing_initializer_is_refused_by_name() {
        let err = SileroV6::from_onnx(&synthetic_onnx(Some("onnx::LSTM_210"))).err();
        assert!(err.is_some_and(|e| e.contains("onnx::LSTM_210")));
    }

    #[test]
    fn bytes_that_are_not_an_onnx_model_are_refused() {
        assert!(SileroV6::from_onnx(b"not a model").is_err());
    }

    #[test]
    fn the_gate_order_follows_pytorch_not_onnx() {
        // ONNX stacks input, output, forget, cell; the model wants input, forget, cell, output.
        let onnx: Vec<f32> = (0..4).flat_map(|g| [g as f32; 2]).collect();
        assert_eq!(
            torch_gate_order(&onnx, 2),
            [0.0, 0.0, 2.0, 2.0, 3.0, 3.0, 1.0, 1.0]
        );
    }
}
