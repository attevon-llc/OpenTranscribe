//! The synthetic Silero model the unit tests run: Silero's initializers with their names and
//! shapes, seeded values and a real Hann DFT basis, so the arithmetic runs without the weights.

use prost::Message;

use super::weights::{ONNX_FLOAT, onnx};
use super::{BINS, CONVS, FILTER, FRAME, GATES, HIDDEN, KERNEL, SileroV6};

/// A small deterministic generator, so the synthetic weights are the same on every run.
pub(super) struct Lcg(pub(super) u64);

impl Lcg {
    pub(super) fn next(&mut self) -> f32 {
        self.0 = self
            .0
            .wrapping_mul(6_364_136_223_846_793_005)
            .wrapping_add(1_442_695_040_888_963_407);
        ((self.0 >> 40) as f32 / (1u64 << 24) as f32) - 0.5
    }
}

/// An ONNX model holding only Silero's initializers, with their names and shapes and seeded
/// values: the model's arithmetic is exercised without the real weights. `without` leaves
/// one initializer out.
pub(super) fn synthetic_onnx(without: Option<&str>) -> Vec<u8> {
    synthetic_onnx_with(without, hann_dft_basis())
}

/// The periodic-Hann-windowed DFT basis Silero's STFT holds, `[2 * BINS, 1, FILTER]`.
pub(super) fn hann_dft_basis() -> Vec<f32> {
    let n = FILTER as f64;
    let window = |i: usize| 0.5 - 0.5 * (std::f64::consts::TAU * i as f64 / n).cos();
    let row = |k: usize, sine: bool| {
        (0..FILTER).map(move |i| {
            let phase = std::f64::consts::TAU * (k * i) as f64 / n;
            let value = if sine { -phase.sin() } else { phase.cos() };
            (window(i) * value) as f32
        })
    };
    let real = (0..BINS).flat_map(|k| row(k, false));
    let imaginary = (0..BINS).flat_map(|k| row(k, true));
    real.chain(imaginary).collect()
}

/// [`synthetic_onnx`] with `basis` as the STFT's basis.
pub(super) fn synthetic_onnx_with(without: Option<&str>, basis: Vec<f32>) -> Vec<u8> {
    let mut rng = Lcg(7);
    let mut shapes: Vec<(String, Vec<usize>)> = vec![
        ("decoder.conv1d.bias".into(), vec![1]),
        ("decoder.conv1d.weight".into(), vec![1, HIDDEN, 1]),
        ("onnx::LSTM_209".into(), vec![1, GATES, HIDDEN]),
        ("onnx::LSTM_210".into(), vec![1, GATES, HIDDEN]),
        ("onnx::LSTM_211".into(), vec![1, 2 * GATES]),
        (
            "encoder.feature_extractor.forward_basis_buffer".into(),
            vec![2 * BINS, 1, FILTER],
        ),
    ];
    for (i, &(inp, out, _)) in CONVS.iter().enumerate() {
        shapes.push((format!("encoder.conv_layers.{i}.bias"), vec![out]));
        shapes.push((
            format!("encoder.conv_layers.{i}.weight"),
            vec![out, inp, KERNEL],
        ));
    }
    let initializer = shapes
        .into_iter()
        .filter(|(name, _)| Some(name.as_str()) != without)
        .map(|(name, shape)| {
            let count: usize = shape.iter().product();
            let values: Vec<f32> = if name.contains("basis") {
                basis.clone()
            } else {
                (0..count).map(|_| rng.next() * 0.4).collect()
            };
            onnx::Tensor {
                dims: shape.iter().map(|d| *d as i64).collect(),
                data_type: ONNX_FLOAT,
                float_data: Vec::new(),
                name,
                raw_data: values.iter().flat_map(|v| v.to_le_bytes()).collect(),
            }
        })
        .collect();
    onnx::Model {
        graph: Some(onnx::Graph { initializer }),
    }
    .encode_to_vec()
}

pub(super) fn model() -> SileroV6 {
    SileroV6::from_onnx(&synthetic_onnx(None)).unwrap()
}

pub(super) fn signal(frames: usize) -> Vec<f32> {
    let mut rng = Lcg(99);
    (0..frames * FRAME)
        .map(|i| (i as f32 * 0.07).sin() * 0.5 + rng.next() * 0.2)
        .collect()
}
