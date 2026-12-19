//! `addmm_f16` against the form every encoder ran before the bias moved into cuBLASLt's epilogue:
//! the FP16 bias written into `y` by `wenc_fill_bias`, then the product accumulated onto it with
//! β = 1 under the same plan. The two forms must agree on every bit, because an encoder's scores
//! are not allowed to move for a speed change (W3 measured one unit in the last place between
//! them on a Whisper product).
//!
//! Needs a GPU, so it runs only with `OT_ENCODER_REQUIRE_GPU=1` (then it fails rather than skips),
//! never on GPU 0:
//!
//! ```text
//! CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 OT_ENCODER_REQUIRE_GPU=1 \
//!     cargo test --release -p ot-encoder --features kernels --lib addmm -- --nocapture --test-threads 1
//! ```
//!
//! The shapes are the encoders' own products: BERT-base and MiniLM (query/key/value, the output
//! projection, both feed-forward layers), DistilBERT's ReLU `pre_classifier`, wav2vec2 base and
//! large, and GLiNER's span head (ReLU). The bias is minus the first row of the bare product, so
//! every output of that row sits at the edge of cancellation and exposes a bias added in another
//! order or precision; a second pass uses a plain pseudo-random bias.

#![expect(
    clippy::unwrap_used,
    clippy::panic,
    reason = "test helpers: any failure must fail the test"
)]

use cudakit::cudarc::driver::CudaSlice;
use cudakit::{Epilogue, Matmul, Operands, Output, Scale};
use half::f16;

use super::{EncoderDevice, addmm_f16};

/// `n` FP16 values in `[-scale, scale)`, the same for the same `seed` (SplitMix64).
fn values(n: usize, seed: u64, scale: f32) -> Vec<u16> {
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

fn device() -> Option<std::sync::Arc<EncoderDevice>> {
    if std::env::var("OT_ENCODER_REQUIRE_GPU").as_deref() != Ok("1") {
        eprintln!("skipped: set OT_ENCODER_REQUIRE_GPU=1 to run the CUDA encoder tests");
        return None;
    }
    if let Err(refused) = ot_engine_core::gpu_guard::check_visible_from_env() {
        panic!("{refused}");
    }
    Some(EncoderDevice::open(0).unwrap())
}

/// (name, rows, outputs, inputs, ReLU)
type Case = (&'static str, usize, usize, usize, bool);

const CASES: &[Case] = &[
    ("bert qkv", 128, 2304, 768, false),
    ("bert attn out", 128, 768, 768, false),
    ("bert ffn up", 128, 3072, 768, false),
    ("bert ffn down", 128, 768, 3072, false),
    ("bert ffn up, 40 rows", 40, 3072, 768, false),
    ("minilm ffn up", 256, 1536, 384, false),
    ("minilm ffn down", 256, 384, 1536, false),
    ("distilbert pre_classifier", 64, 768, 768, true),
    ("w2v2 feature projection", 399, 768, 512, false),
    ("w2v2 base ffn up", 399, 3072, 768, false),
    ("w2v2 base ffn down", 399, 768, 3072, false),
    ("w2v2 large ffn up", 399, 4096, 1024, false),
    ("w2v2 large ffn down", 399, 1024, 4096, false),
    ("span project", 96, 768, 768, true),
    ("span project, wide", 96, 3072, 768, true),
    ("whisper turbo qkv", 40, 3840, 1280, false),
];

/// The FP16 linear layer's matmul, with a ReLU epilogue when `relu`.
fn linear_spec(rows: usize, outputs: usize, inputs: usize, relu: bool) -> Matmul {
    let spec = Matmul::linear(rows, outputs, inputs, Operands::F16).with_output(Output::F16);
    if relu {
        spec.with_epilogue(Epilogue::Relu)
    } else {
        spec
    }
}

/// The pre-epilogue form: fill, then β = 1.
fn fill_form(
    device: &EncoderDevice,
    (rows, outputs, inputs, relu): (usize, usize, usize, bool),
    (x, w, bias): (&CudaSlice<u16>, &CudaSlice<u16>, &CudaSlice<u16>),
) -> Vec<u16> {
    let gpu = device.runtime.gpu();
    let stream = gpu.stream();
    let spec = linear_spec(rows, outputs, inputs, relu);
    let plan = device.plans.plan(gpu, spec).unwrap();
    let mut y = stream.alloc_zeros::<u16>(rows * outputs).unwrap();
    device
        .kernels
        .glue
        .fill_bias(stream, &mut y.as_view_mut(), &bias.as_view(), outputs)
        .unwrap();
    gpu.matmul(&plan, Scale::ACCUMULATE, &x.as_view(), &w.as_view(), &mut y)
        .unwrap();
    stream.clone_dtoh(&y).unwrap()
}

/// What the encoders call.
fn addmm(
    device: &EncoderDevice,
    (rows, outputs, inputs, relu): (usize, usize, usize, bool),
    (x, w, bias): (&CudaSlice<u16>, &CudaSlice<u16>, &CudaSlice<u16>),
) -> Vec<u16> {
    let gpu = device.runtime.gpu();
    let stream = gpu.stream();
    let spec = linear_spec(rows, outputs, inputs, relu);
    let mut y = stream.alloc_zeros::<u16>(rows * outputs).unwrap();
    let plan = device.plans.plan(gpu, spec).unwrap();
    addmm_f16(
        (gpu, &device.kernels.glue),
        &plan,
        (&x.as_view(), &w.as_view(), Some(&bias.as_view())),
        &mut y.as_view_mut(),
        outputs,
    )
    .unwrap();
    stream.clone_dtoh(&y).unwrap()
}

/// The differing values of `a` and `b`: how many, and the first (index, a, b).
fn differences(a: &[u16], b: &[u16]) -> (usize, Option<(usize, u16, u16)>) {
    let mut count = 0;
    let mut first = None;
    for (i, (p, q)) in a.iter().zip(b).enumerate() {
        if p != q {
            count += 1;
            first.get_or_insert((i, *p, *q));
        }
    }
    (count, first)
}

#[test]
fn addmm_f16_is_bit_equal_to_fill_and_accumulate() {
    let Some(device) = device() else { return };
    let gpu = device.runtime.gpu();
    let stream = gpu.stream();
    let mut failures = Vec::new();
    for (idx, &(name, rows, outputs, inputs, relu)) in CASES.iter().enumerate() {
        let seed = 0x5EED_0000 + idx as u64;
        let x = stream
            .clone_htod(&values(rows * inputs, seed, 1.0))
            .unwrap();
        let w = stream
            .clone_htod(&values(outputs * inputs, seed ^ 1, 0.05))
            .unwrap();
        // Minus the first row of the bare product: the bias that sits at the edge of cancellation.
        let bare = Matmul::linear(rows, outputs, inputs, Operands::F16).with_output(Output::F16);
        let plan = device.plans.plan(gpu, bare).unwrap();
        let mut product = stream.alloc_zeros::<u16>(rows * outputs).unwrap();
        gpu.matmul(
            &plan,
            Scale::OVERWRITE,
            &x.as_view(),
            &w.as_view(),
            &mut product,
        )
        .unwrap();
        let first = stream.clone_dtoh(&product.slice(..outputs)).unwrap();
        let cancelling: Vec<u16> = first.iter().map(|b| b ^ 0x8000).collect();
        for (label, bias) in [
            ("cancelling bias", cancelling),
            ("random bias", values(outputs, seed ^ 2, 0.5)),
        ] {
            let bias = stream.clone_htod(&bias).unwrap();
            let shape = (rows, outputs, inputs, relu);
            let operands = (&x, &w, &bias);
            let want = fill_form(&device, shape, operands);
            let got = addmm(&device, shape, operands);
            let (count, first) = differences(&got, &want);
            eprintln!("{name} [{rows}x{outputs}x{inputs}] {label}: {count} values differ");
            if count != 0 {
                failures.push(format!(
                    "{name} [{rows}x{outputs}x{inputs}] {label}: {count} of {} differ, first {first:?}",
                    want.len()
                ));
            }
        }
    }
    assert!(failures.is_empty(), "{}", failures.join("\n"));
}
