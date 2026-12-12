//! Batch invariance of the native Whisper runtime on the GPU (plan
//! the Whisper loader design notes, contract BI-1): a
//! window's result must not depend on its batch neighbours, the batch size, its slot, the lane's
//! span or the refill order. Every comparison is on raw bits.
//!
//! Why it is probed rather than argued: cuBLASLt picks its algorithm per full product spec, the
//! row count included, and a different tile or split-K count changes each output element's
//! summation order (cuBLAS "Results reproducibility", "GEMM algorithms numerical behavior",
//! <https://docs.nvidia.com/cuda/cublas/index.html>; Thinking Machines, "Defeating Nondeterminism
//! in LLM Inference", <https://thinkingmachines.ai/blog/defeating-nondeterminism-in-llm-inference/>).
//! The probes name the sites that vary, so a fix touches only those.
//!
//! - `products`: every linear product of the model at every row count a site presents: row `r`
//!   of a batch equals the same row computed alone (the smallest batch), heuristic and tuned.
//! - `kernels`: layer norm, add-layer-norm and the encoder attention, per row or window.
//! - `encoder`: a window's cross K/V alone and inside batches of 2 to 16 at every position, on
//!   the fused attention and, with the runtime's tier limited to sm_75, on the unfused attention
//!   a Turing card runs.
//! - `mel`: a window's features alone and in batches, from device pages and from host windows.
//! - `int8` (feature `int8`, turbo's INT8 export, `OT_WHISPER_TURBO_I8_DIR`): each W8A8 product
//!   of one window equals its host emulation (`ot_whisper::quant::linear_w8a8`) bit for bit and
//!   the same window inside batches of 2, 5 and 8, and the INT8 encoder pass is batch-invariant
//!   as the FP16 one (OD-1).
//! - `bias_epilogue` (`tests/bias_epilogue/mod.rs`): the bias in the cuBLASLt epilogue
//!   against the fill-and-accumulate form it replaced, the algorithm that carries over to it and
//!   its launch count.
//! - `one_pass` (`tests/one_pass/mod.rs`): the one-pass alignment against the stepwise replay
//!   (a one-row lane) at 1, 8 and 32 groups, bit for bit, and no replay group-step.
//! - `lanes`: windows decoded alone and together, in reversed and rotated orders and in a lane
//!   that refills, in the decode lane (beam 5 and greedy, with word alignment) and in the
//!   language-detection lane: tokens, scores and alignment matrices.
//!
//! Needs the exported turbo model and a recording's window dump (`OT_WHISPER_TURBO_DIR`,
//! `OT_WHISPER_WINDOWS_DIR`; defaults are found in the main checkout). GPU only, under the guard
//! of `tests/gpu` (`OT_WHISPER_REQUIRE_GPU=1`, never GPU 0):
//!
//!   CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 OT_WHISPER_REQUIRE_GPU=1 \
//!     cargo test --release -p ot-whisper --features kernels --test batch_invariance_gpu \
//!     -- --nocapture --test-threads=1

mod bi_support;
mod bias_epilogue;
mod gpu;
mod one_pass;

use std::collections::BTreeMap;
use std::ops::Range;
use std::sync::Arc;

use bi_support::{ProbeResult, Recording, Report, Rng, one_at_a_time, turbo};
use cudakit::cudarc::driver::{CudaSlice, CudaView};
use cudakit::{Matmul, Operands, Output, Tuning};
use ot_whisper::align::AlignMatrix;
use ot_whisper::cuda::DeviceError;
use ot_whisper::cuda::encoder::{CrossSlots, DeviceEncoder};
use ot_whisper::cuda::gemm::Layer;
use ot_whisper::cuda::input::DeviceInput;
use ot_whisper::cuda::model::{ModelOptions, TuneOptions, norm};
use ot_whisper::cuda::rows::Site;
use ot_whisper::cuda::{CudaLane, DeviceModel, StepLaunch};
use ot_whisper::input::{DevicePages, PcmSource, PcmWindow, WindowSource};
use ot_whisper::kernels::WhisperRuntime;
use ot_whisper::kernels::attn::EncoderAttention;
use ot_whisper::lane::{LaneConfig, LaneRules, LaneShape, LaneWindow, OpenGate, WhisperLane};
use ot_whisper::layout::{self, part};
use ot_whisper::lid::{language_prompt, language_rules, language_search};
use ot_whisper::mel::device::host_features;
use ot_whisper::observe::ModelObserver;
use ot_whisper::reference::attn::EncAttention;
use ot_whisper::reference::search::{Arithmetic, WindowResult, WindowSearch};
use ot_whisper::weights::ModelWeights;
use ot_whisper::xkv::XkvLayout;

/// Windows of the recording the probes use.
const WINDOWS: usize = 16;

/// Row counts of a decoder product: every span of a lane of up to 8 groups of beam 5 or greedy.
const DECODER_ROWS: Range<usize> = 1..49;

/// Window counts of an encoder batch.
const ENCODER_BATCHES: [usize; 10] = [1, 2, 3, 4, 5, 6, 7, 8, 12, 16];

fn card() -> ProbeResult<Option<WhisperRuntime>> {
    Ok(gpu::runtime())
}

/// The model on `runtime`; tuned by timing into a temporary volume when `tuned`.
fn model<'r>(
    runtime: &'r WhisperRuntime,
    weights: &ModelWeights,
    tuned: Option<&std::path::Path>,
) -> ProbeResult<DeviceModel<'r>> {
    let options = ModelOptions {
        tune: tuned.map(|models| TuneOptions {
            models: models.to_owned(),
            tuning: Some(Tuning::default()),
        }),
        ..ModelOptions::default()
    };
    Ok(DeviceModel::with_options(runtime, weights, options)?)
}

/// The algorithm cuBLASLt's heuristic offers first for the product, as the cudakit config line.
fn heuristic_config(
    model: &DeviceModel<'_>,
    rows: usize,
    n: usize,
    k: usize,
    f32_out: bool,
) -> String {
    let gpu = model.runtime().gpu();
    let out = if f32_out { Output::F32 } else { Output::F16 };
    let spec = Matmul::linear(rows, n, k, Operands::F16).with_output(out);
    gpu.matmul_plan(spec)
        .and_then(|p| gpu.matmul_algo_config(p.algo()))
        .map_or_else(|e| format!("({e})"), |c| c.to_string())
}

fn download(model: &DeviceModel<'_>, buffer: &CudaSlice<u16>) -> ProbeResult<Vec<u16>> {
    Ok(model.runtime().stream().clone_dtoh(buffer)?)
}

/// One linear layer at `multiples` windows of `unit` rows: window `j` of every batch equals window
/// `j` computed alone.
#[expect(
    clippy::too_many_arguments,
    reason = "a probe's coordinates: what, where and the row counts"
)]
fn probe_linear(
    report: &mut Report,
    model: &DeviceModel<'_>,
    (site, label): (Site, &str),
    layer: (&CudaView<'_, u16>, &CudaView<'_, u16>),
    unit: usize,
    multiples: &[usize],
    rng: &mut Rng,
) -> ProbeResult {
    let (w, b) = layer;
    let (n, k) = (b.len(), w.len() / b.len());
    let stream = model.runtime().stream();
    let most = multiples.iter().copied().max().unwrap_or(1);
    let x = stream.clone_htod(&rng.f16s(most * unit * k, 0.5))?;
    let run = |rows: usize, from: usize| -> ProbeResult<Vec<u16>> {
        let mut y = stream.alloc_zeros::<u16>(rows * n)?;
        let x = x.slice(from * k..(from + rows) * k);
        model.linear(
            (site, rows),
            &x,
            Layer { w, b: Some(b) },
            &mut y.as_view_mut(),
        )?;
        download(model, &y)
    };
    let alone: Vec<Vec<u16>> = (0..most)
        .map(|j| run(unit, j * unit))
        .collect::<ProbeResult<_>>()?;
    for &count in multiples {
        let batch = run(count * unit, 0)?;
        for (j, want) in alone.iter().enumerate().take(count) {
            let got = &batch[j * unit * n..(j + 1) * unit * n];
            report.bits(
                || {
                    format!(
                        "{label} [{n}x{k}] window {j} of {count}x{unit} rows vs alone ({}, alone {})",
                        heuristic_config(model, count * unit, n, k, false),
                        heuristic_config(model, unit, n, k, false)
                    )
                },
                got,
                want,
            );
        }
    }
    Ok(())
}

/// One linear product of the model: where it runs, its weight and bias, the rows of one window
/// (`unit`) and the window counts a batch of it comes in.
struct Case<'m> {
    site: Site,
    label: String,
    w: CudaView<'m, u16>,
    b: CudaView<'m, u16>,
    unit: usize,
    multiples: Vec<usize>,
}

/// Every FP16 product of the model with a bias, at layer 0: the encoder's two convolutions and
/// four projections, the cross K/V of the first decoder layer and the decoder's six projections.
/// The logits (no bias, FP32 output) are [`probe_logits`]'s.
fn cases<'m>(model: &'m DeviceModel<'_>) -> ProbeResult<Vec<Case<'m>>> {
    let w = model.weights();
    let dims = model.dims();
    let (frames, positions) = (dims.input_frames(), dims.max_source_positions);
    let pair = |l: usize, enc: bool, name: &str| -> ProbeResult<_> {
        let get = |suffix: &str| {
            if enc {
                w.enc(l, &format!("{name}.{suffix}"))
            } else {
                w.dec(l, &format!("{name}.{suffix}"))
            }
        };
        Ok((get("w")?, get("b")?))
    };
    let mut out = Vec::new();
    let mut push = |site, label: String, (w, b), unit, multiples: Vec<usize>| {
        out.push(Case {
            site,
            label,
            w,
            b,
            unit,
            multiples,
        });
    };
    let windows = ENCODER_BATCHES.to_vec();
    push(
        Site::Encoder,
        "Encoder conv1".into(),
        (w.get(layout::CONV1_W)?, w.get(layout::CONV1_B)?),
        frames,
        windows.clone(),
    );
    push(
        Site::Encoder,
        "Encoder conv2".into(),
        (w.get(layout::CONV2_W)?, w.get(layout::CONV2_B)?),
        positions,
        windows.clone(),
    );
    for name in ["qkv", "out", "fc1", "fc2"] {
        push(
            Site::Encoder,
            format!("Encoder {name}"),
            pair(0, true, name)?,
            positions,
            windows.clone(),
        );
    }
    push(
        Site::Encoder,
        "Encoder xkv".into(),
        (w.dec(0, part::XKV_W)?, w.dec(0, part::XKV_B)?),
        positions,
        windows,
    );
    for name in ["qkv", "out", "xq", "xout", "fc1", "fc2"] {
        push(
            Site::Decoder,
            format!("Decoder {name}"),
            pair(0, false, name)?,
            1,
            DECODER_ROWS.collect(),
        );
    }
    Ok(out)
}

fn probe_products(tuned: bool) -> ProbeResult {
    let _card = one_at_a_time();
    let Some(runtime) = card()? else {
        return Ok(());
    };
    let weights = turbo()?;
    let volume = tempfile::tempdir()?;
    let model = model(&runtime, &weights, tuned.then(|| volume.path()))?;
    let mut report = Report::new(if tuned {
        "products-tuned"
    } else {
        "products-heuristic"
    });
    let mut rng = Rng::new(7);
    for case in cases(&model)? {
        probe_linear(
            &mut report,
            &model,
            (case.site, &case.label),
            (&case.w, &case.b),
            case.unit,
            &case.multiples,
            &mut rng,
        )?;
    }
    let rows: Vec<usize> = DECODER_ROWS.collect();
    probe_logits(&mut report, &model, &rows, &mut rng)?;
    report.finish()
}

/// The logits product, FP32 output, at every decoder row count.
fn probe_logits(
    report: &mut Report,
    model: &DeviceModel<'_>,
    rows: &[usize],
    rng: &mut Rng,
) -> ProbeResult {
    let embed = model.weights().get(layout::DEC_EMBED)?;
    let d = model.dims().d_model;
    let vocab = embed.len() / d;
    let stream = model.runtime().stream();
    let most = rows.iter().copied().max().unwrap_or(1);
    let x = stream.clone_htod(&rng.f16s(most * d, 0.5))?;
    let run = |count: usize, from: usize| -> ProbeResult<Vec<u32>> {
        let mut y = stream.alloc_zeros::<f32>(count * vocab)?;
        model.linear_f32(
            count,
            &x.slice(from * d..(from + count) * d),
            &embed,
            &mut y.as_view_mut(),
        )?;
        Ok(stream.clone_dtoh(&y)?.iter().map(|v| v.to_bits()).collect())
    };
    let alone: Vec<Vec<u32>> = (0..most).map(|r| run(1, r)).collect::<ProbeResult<_>>()?;
    for &count in rows {
        let batch = run(count, 0)?;
        for (r, want) in alone.iter().enumerate().take(count) {
            let got = &batch[r * vocab..(r + 1) * vocab].to_vec();
            report.equal(
                || {
                    format!(
                        "Logits [{vocab}x{d}] row {r} of {count} rows vs alone ({}, alone {})",
                        heuristic_config(model, count, vocab, d, true),
                        heuristic_config(model, 1, vocab, d, true)
                    )
                },
                got,
                want,
            );
        }
    }
    Ok(())
}

#[test]
fn products_are_batch_invariant_with_heuristic_plans() -> ProbeResult {
    probe_products(false)
}

#[test]
fn products_are_batch_invariant_with_tuned_plans() -> ProbeResult {
    probe_products(true)
}

#[test]
fn row_kernels_are_batch_invariant() -> ProbeResult {
    let _card = one_at_a_time();
    let Some(runtime) = card()? else {
        return Ok(());
    };
    let weights = turbo()?;
    let model = model(&runtime, &weights, None)?;
    let mut report = Report::new("kernels");
    let mut rng = Rng::new(11);
    let stream = runtime.stream();
    let d = model.dims().d_model;
    let ln = model.norm_tensors(layout::ENC_LN_W, layout::ENC_LN_B)?;
    let glue = model.glue();
    let rows = 8 * 1500;
    let x_host = rng.f16s(rows * d, 2.0);
    let dx_host = rng.f16s(rows * d, 0.5);
    // Layer norm and the fused add-layer-norm: a row's result against the same row in a batch,
    // over the encoder's window batches and the decoder's row counts.
    for count in [1usize, 2, 5, 8, 17, 40, 48, 1500, 8 * 1500] {
        let x = stream.clone_htod(&x_host[..count * d])?;
        let mut out = stream.alloc_zeros::<u16>(count * d)?;
        glue.layernorm(stream, &x.as_view(), norm(&ln), &mut out.as_view_mut())?;
        let batch = download(&model, &out)?;
        let mut x_add = stream.clone_htod(&x_host[..count * d])?;
        let mut dx = stream.clone_htod(&dx_host[..count * d])?;
        glue.add_layernorm(
            stream,
            &mut x_add.as_view_mut(),
            &mut dx.as_view_mut(),
            norm(&ln),
        )?;
        let (batch_x, batch_dx) = (download(&model, &x_add)?, download(&model, &dx)?);
        for r in (0..count).step_by((count / 16).max(1)) {
            let xr = stream.clone_htod(&x_host[r * d..(r + 1) * d])?;
            let mut one = stream.alloc_zeros::<u16>(d)?;
            glue.layernorm(stream, &xr.as_view(), norm(&ln), &mut one.as_view_mut())?;
            report.bits(
                || format!("layernorm row {r} of {count} vs alone"),
                &batch[r * d..(r + 1) * d],
                &download(&model, &one)?,
            );
            let mut xr = stream.clone_htod(&x_host[r * d..(r + 1) * d])?;
            let mut dxr = stream.clone_htod(&dx_host[r * d..(r + 1) * d])?;
            glue.add_layernorm(
                stream,
                &mut xr.as_view_mut(),
                &mut dxr.as_view_mut(),
                norm(&ln),
            )?;
            report.bits(
                || format!("add_layernorm x row {r} of {count} vs alone"),
                &batch_x[r * d..(r + 1) * d],
                &download(&model, &xr)?,
            );
            report.bits(
                || format!("add_layernorm dx row {r} of {count} vs alone"),
                &batch_dx[r * d..(r + 1) * d],
                &download(&model, &dxr)?,
            );
        }
    }
    // The encoder attention: a window's output alone and inside a batch.
    let attn = EncoderAttention::load(&runtime, 4)?;
    let (frames, most) = (1500, 8);
    let qkv_host = rng.f16s(most * frames * 3 * d, 1.0);
    let qkv = stream.clone_htod(&qkv_host)?;
    let run = |batch: usize, from: usize| -> ProbeResult<Vec<u16>> {
        let mut out = stream.alloc_zeros::<u16>(batch * frames * d)?;
        let slice = qkv.slice(from * frames * 3 * d..(from + batch) * frames * 3 * d);
        attn.launch(
            stream,
            &slice,
            &mut out.as_view_mut(),
            EncAttention { batch, frames, d },
        )?;
        download(&model, &out)
    };
    let alone: Vec<Vec<u16>> = (0..most).map(|j| run(1, j)).collect::<ProbeResult<_>>()?;
    for batch in [2usize, 3, 4, 8] {
        let got = run(batch, 0)?;
        for (j, want) in alone.iter().enumerate().take(batch) {
            report.bits(
                || format!("encoder attention window {j} of {batch} vs alone"),
                &got[j * frames * d..(j + 1) * frames * d],
                want,
            );
        }
    }
    report.finish()
}

/// A window's cross K/V slot alone and at every position of batches of 2 to 16.
#[test]
fn the_encoder_pass_is_batch_invariant() -> ProbeResult {
    let _card = one_at_a_time();
    let Some(runtime) = card()? else {
        return Ok(());
    };
    let weights = turbo()?;
    let model = model(&runtime, &weights, None)?;
    encoder_identity(
        &runtime,
        &model,
        weights.manifest().tokens.no_timestamps,
        "encoder",
    )
}

/// The same probe with the runtime's tier limited to sm_75: the unfused attention (cuBLASLt
/// score and value products around a row softmax) a Turing card runs.
#[test]
fn the_unfused_sm75_encoder_pass_is_batch_invariant() -> ProbeResult {
    let _card = one_at_a_time();
    let Some(runtime) = gpu::runtime_with(cudakit::Options {
        tier: Some(cudakit::PtxTier::Sm75),
        ..cudakit::Options::default()
    }) else {
        return Ok(());
    };
    let weights = turbo()?;
    let model = model(&runtime, &weights, None)?;
    encoder_identity(
        &runtime,
        &model,
        weights.manifest().tokens.no_timestamps,
        "unfused sm_75 encoder",
    )
}

/// A window's cross K/V alone against the same window inside batches, on `model`.
fn encoder_identity(
    runtime: &WhisperRuntime,
    model: &DeviceModel<'_>,
    no_timestamps: u32,
    label: &'static str,
) -> ProbeResult {
    let recording = Recording::load(WINDOWS, no_timestamps)?;
    let n_mels = model.dims().num_mel_bins;
    let inputs: Vec<WindowSource> = (0..WINDOWS)
        .map(|i| Ok(recording.features(i, n_mels)?.into()))
        .collect::<ProbeResult<_>>()?;
    let layout = XkvLayout::new(&model.dims(), WINDOWS);
    let mut slots = CrossSlots::new(runtime, layout)?;
    let mut encoder = DeviceEncoder::new(model, WINDOWS)?;
    let stream = runtime.stream();
    let per = layout.slot_elements();
    let slot_bits = |slots: &CrossSlots, slot: usize| -> ProbeResult<Vec<u16>> {
        Ok(stream.clone_dtoh(&slots.kv.slice(slot * per..(slot + 1) * per))?)
    };
    let mut report = Report::new(label);
    let mut rng = Rng::new(5);
    for target in [0usize, 5] {
        encoder.encode(model, &[&inputs[target]], &[0], &mut slots)?;
        let alone = slot_bits(&slots, 0)?;
        for batch in [2usize, 4, 8, 16] {
            for position in [0, batch / 2, batch - 1] {
                let mut others: Vec<usize> = rng
                    .permutation(WINDOWS)
                    .into_iter()
                    .filter(|w| *w != target)
                    .take(batch - 1)
                    .collect();
                others.insert(position, target);
                let batch_inputs: Vec<&WindowSource> = others.iter().map(|w| &inputs[*w]).collect();
                let slot_ids: Vec<usize> = (0..batch).collect();
                encoder.encode(model, &batch_inputs, &slot_ids, &mut slots)?;
                report.bits(
                    || format!("cross K/V of window {target} at position {position} of a batch of {batch} vs alone"),
                    &slot_bits(&slots, position)?,
                    &alone,
                );
            }
        }
    }
    report.finish()
}

/// Each W8A8 encoder product of layer 0 and the last layer: window 0 equals its host emulation
/// (first 16 rows, all outputs; the INT32 sums are exact, so equality is bit for bit) and
/// window `j` of batches of 2, 5 and 8 windows equals window `j` alone.
#[cfg(feature = "int8")]
#[test]
fn int8_products_equal_their_emulation_whatever_the_batch() -> ProbeResult {
    use ot_whisper::cuda::gemm::{Int8Layer, Int8Scratch};

    let _card = one_at_a_time();
    let Some(runtime) = card()? else {
        return Ok(());
    };
    let weights = bi_support::turbo_i8()?;
    let model = model(&runtime, &weights, None)?;
    let dims = model.dims();
    let positions = dims.max_source_positions;
    let stream = runtime.stream();
    let mut report = Report::new("int8 products");
    let mut rng = Rng::new(11);
    let multiples = [1usize, 2, 5, 8];
    let most = 8;
    let mut scratch = Int8Scratch::new(
        stream,
        most * positions,
        dims.encoder_ffn_dim,
        dims.encoder_ffn_dim,
    )?;
    for layer in [0, dims.encoder_layers - 1] {
        for p in [part::QKV_W, part::OUT_W, part::FC1_W, part::FC2_W] {
            let name = layout::enc(layer, p);
            let w = model
                .weights()
                .int8(&name)
                .ok_or_else(|| format!("{name} is not INT8 in the INT8 export"))?;
            let b_name = format!("{}.b", name.strip_suffix(".w").unwrap_or(&name));
            let b = model.weights().get(&b_name)?;
            let (n, k) = (w.scale.len(), w.q.len() / w.scale.len());
            let host_x = rng.f16s(most * positions * k, 0.5);
            let x = stream.clone_htod(&host_x)?;
            let (q, sw) = (w.q.as_view(), w.scale.as_view());
            let layer8 = Int8Layer {
                w: &q,
                sw: &sw,
                b: &b,
            };
            let mut run = |rows: usize, from: usize| -> ProbeResult<Vec<u16>> {
                let mut y = stream.alloc_zeros::<u16>(rows * n)?;
                let xs = x.slice(from * k..(from + rows) * k);
                model.linear_w8a8(
                    (Site::Encoder, rows),
                    (&xs, &mut y.as_view_mut()),
                    layer8,
                    &mut scratch,
                )?;
                download(&model, &y)
            };
            let alone: Vec<Vec<u16>> = (0..most)
                .map(|j| run(positions, j * positions))
                .collect::<ProbeResult<_>>()?;
            let emulated = ot_whisper::quant::linear_w8a8(
                &host_x[..16 * k],
                16,
                &stream.clone_dtoh(&w.q)?,
                &stream.clone_dtoh(&w.scale)?,
                &stream.clone_dtoh(&b)?,
            );
            report.bits(
                || format!("{name} [{n}x{k}] window 0, 16 rows vs the host emulation"),
                &alone[0][..16 * n],
                &emulated,
            );
            for count in multiples {
                let batch = run(count * positions, 0)?;
                for (j, want) in alone.iter().enumerate().take(count) {
                    report.bits(
                        || format!("{name} [{n}x{k}] window {j} of {count} vs alone"),
                        &batch[j * positions * n..(j + 1) * positions * n],
                        want,
                    );
                }
            }
        }
    }
    report.finish()
}

/// The INT8 encoder pass: a window's cross K/V alone equals the same window at every position
/// of batches of 2, 4, 8 and 16 (in chunks of `INT8_CHUNK_WINDOWS` windows).
#[cfg(feature = "int8")]
#[test]
fn the_int8_encoder_pass_is_batch_invariant() -> ProbeResult {
    let _card = one_at_a_time();
    let Some(runtime) = card()? else {
        return Ok(());
    };
    let weights = bi_support::turbo_i8()?;
    let model = model(&runtime, &weights, None)?;
    encoder_identity(
        &runtime,
        &model,
        weights.manifest().tokens.no_timestamps,
        "int8 encoder",
    )
}

/// PCM pages on the device, as the engine's arena holds them.
struct Pages(Vec<CudaSlice<u8>>);

impl std::fmt::Debug for Pages {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("Pages")
    }
}

const PAGE: usize = 480_000;

impl PcmSource for Pages {
    fn page_samples(&self) -> usize {
        PAGE
    }

    fn with_device_pages(
        &self,
        pages: Range<usize>,
        read: &mut dyn FnMut(DevicePages<'_>) -> Result<(), DeviceError>,
    ) -> Result<(), DeviceError> {
        let views: Vec<CudaView<'_, u8>> = self.0[pages.clone()]
            .iter()
            .map(CudaSlice::as_view)
            .collect();
        read(DevicePages {
            first_page: pages.start,
            pages: &views,
            uploaded: None,
        })
    }
}

/// The device log-mel of a window alone and in batches, from device pages and from host windows.
#[test]
fn the_device_log_mel_is_batch_invariant() -> ProbeResult {
    let _card = one_at_a_time();
    let Some(runtime) = card()? else {
        return Ok(());
    };
    let weights = turbo()?;
    let model = model(&runtime, &weights, None)?;
    let recording = Recording::load(WINDOWS, weights.manifest().tokens.no_timestamps)?;
    let stream = runtime.stream();
    let pages = Pages(
        recording
            .pcm
            .chunks(PAGE)
            .map(|page| {
                stream.clone_htod(
                    &page
                        .iter()
                        .flat_map(|s| s.to_le_bytes())
                        .collect::<Vec<u8>>(),
                )
            })
            .collect::<Result<_, _>>()?,
    );
    let source: Arc<dyn PcmSource> = Arc::new(pages);
    let windows: Vec<PcmWindow> = recording
        .ranges
        .iter()
        .map(|ranges| PcmWindow {
            source: Arc::clone(&source),
            ranges: ranges.clone(),
        })
        .collect();
    let n_mels = model.dims().num_mel_bins;
    let per = n_mels * model.dims().input_frames();
    let mut front = DeviceInput::new(&model, WINDOWS)?;
    let mut arena = |picked: &[usize]| -> ProbeResult<Vec<u16>> {
        let refs: Vec<&PcmWindow> = picked.iter().map(|i| &windows[*i]).collect();
        let mut out = stream.alloc_zeros::<u16>(picked.len() * per)?;
        front.features(&model, &refs, &mut out.as_view_mut())?;
        Ok(stream.clone_dtoh(&out)?)
    };
    let mel = model.device_mel()?;
    let host = |picked: &[usize]| -> ProbeResult<Vec<u16>> {
        let pcm: Vec<Vec<i16>> = picked
            .iter()
            .map(|i| recording.windows[*i].clone())
            .collect();
        Ok(host_features(&runtime, &mel, &pcm)?
            .into_iter()
            .flatten()
            .map(|v| half::f16::from_f32(v).to_bits())
            .collect())
    };
    let mut report = Report::new("mel");
    let mut rng = Rng::new(3);
    for target in [0usize, 7] {
        let alone = arena(&[target])?;
        report.bits(
            || format!("window {target}: host windows alone vs device pages alone"),
            &host(&[target])?,
            &alone,
        );
        for batch in [2usize, 3, 4, 8, 16] {
            for position in [0, batch / 2, batch - 1] {
                let mut picked: Vec<usize> = rng
                    .permutation(WINDOWS)
                    .into_iter()
                    .filter(|w| *w != target)
                    .take(batch - 1)
                    .collect();
                picked.insert(position, target);
                let at = position * per..(position + 1) * per;
                report.bits(
                    || format!("window {target} at {position} of {batch}, device pages vs alone"),
                    &arena(&picked)?[at.clone()],
                    &alone,
                );
                report.bits(
                    || format!("window {target} at {position} of {batch}, host windows vs alone"),
                    &host(&picked)?[at],
                    &alone,
                );
            }
        }
    }
    report.finish()
}

/// What a lane returns for a window: its hypotheses and its alignment.
type Decoded = (WindowResult, Option<AlignMatrix>);

/// One lane of `groups` x `width` over the model, with word alignment when `align`.
struct Probe<'m, 'r> {
    lane: WhisperLane<CudaLane<'m, 'r>, usize>,
    search: WindowSearch,
    prompt: Vec<u32>,
}

impl<'m, 'r> Probe<'m, 'r> {
    fn new(
        model: &'m DeviceModel<'r>,
        weights: &ModelWeights,
        shape: (usize, usize),
        (search, prompt): (WindowSearch, Vec<u32>),
        align: bool,
    ) -> ProbeResult<Self> {
        let heads = &weights.manifest().alignment_heads;
        let mut lane_shape = LaneShape::of_model(&model.dims(), shape.0, shape.1);
        if align {
            lane_shape = lane_shape.aligning(heads.len());
        }
        let rules = LaneRules::of(&search.rules);
        let mut device = CudaLane::new(model, lane_shape, &rules, StepLaunch::Graphs)?;
        if align {
            device = device.with_alignment(heads, weights.manifest().word_timing.post())?;
        }
        let config = LaneConfig {
            steps_per_check: 8,
            rules,
        };
        Ok(Self {
            lane: WhisperLane::new(device, config)?,
            search,
            prompt,
        })
    }

    /// The probe, its lane reporting to `observer`.
    fn observed(self, observer: Arc<dyn ModelObserver>) -> Self {
        Self {
            lane: self.lane.with_observer(observer),
            ..self
        }
    }

    /// Decodes `order` of `inputs`, admitting as groups free up; results by input index.
    fn decode(
        &mut self,
        inputs: &[(WindowSource, Option<ot_whisper::lane::AlignRequest>)],
        order: &[usize],
    ) -> ProbeResult<BTreeMap<usize, Decoded>> {
        let mut out = BTreeMap::new();
        let mut queue = order.iter().copied().peekable();
        while queue.peek().is_some() || !self.lane.is_idle() {
            while self.lane.free_groups() > 0 {
                let Some(i) = queue.next() else { break };
                let window = LaneWindow {
                    input: inputs[i].0.clone(),
                    prompt: self.prompt.clone(),
                    search: self.search.clone(),
                    align: inputs[i].1.clone(),
                    capture: false,
                    tag: i,
                };
                self.lane.admit(window).map_err(|r| r.error)?;
            }
            for done in self.lane.advance(&mut OpenGate)?.finished {
                out.insert(done.tag, (done.result?, done.alignment));
            }
        }
        Ok(out)
    }
}

/// What differs between two decodes of one window: tokens, scores, alignment.
fn describe(got: &Decoded, want: &Decoded) -> String {
    let (g, w) = (&got.0.hypotheses[0], &want.0.hypotheses[0]);
    let common = g
        .tokens
        .iter()
        .zip(&w.tokens)
        .take_while(|(a, b)| a == b)
        .count();
    let mut parts = vec![format!(
        "tokens {} vs {}, first differing at {}",
        g.tokens.len(),
        w.tokens.len(),
        if g.tokens == w.tokens {
            "none".to_owned()
        } else {
            common.to_string()
        }
    )];
    parts.push(format!("score {} vs {}", g.score, w.score));
    parts.push(format!(
        "no_speech {}",
        if got.0.no_speech_prob.to_bits() == want.0.no_speech_prob.to_bits() {
            "equal"
        } else {
            "differs"
        }
    ));
    parts.push(match (&got.1, &want.1) {
        (Some(a), Some(b)) if a.values.len() == b.values.len() => {
            let n = a
                .values
                .iter()
                .zip(&b.values)
                .filter(|(x, y)| x.to_bits() != y.to_bits())
                .count();
            let probs = a
                .text_token_probs
                .iter()
                .zip(&b.text_token_probs)
                .filter(|(x, y)| x.to_bits() != y.to_bits())
                .count();
            format!(
                "alignment {n} of {} values and {probs} token probabilities differ",
                a.values.len()
            )
        }
        (None, None) => "no alignment".to_owned(),
        _ => "alignment shapes differ".to_owned(),
    });
    parts.join("; ")
}

/// Every order's results against the windows decoded alone.
fn compare_orders(
    report: &mut Report,
    label: &str,
    probe: &mut Probe<'_, '_>,
    inputs: &[(WindowSource, Option<ot_whisper::lane::AlignRequest>)],
    orders: &[(&str, Vec<usize>)],
) -> ProbeResult {
    let mut alone = BTreeMap::new();
    for i in 0..inputs.len() {
        alone.extend(probe.decode(inputs, &[i])?);
    }
    for (name, order) in orders {
        let together = probe.decode(inputs, order)?;
        for (i, want) in &alone {
            report.compare((&together[i], want), |got, want| {
                format!(
                    "{label}: window {i} in order {name} vs alone: {}",
                    describe(got, want)
                )
            });
        }
    }
    Ok(())
}

/// Windows decoded alone and together in the decode lanes and the language-detection lanes.
#[test]
fn lanes_decode_a_window_the_same_whatever_its_neighbours() -> ProbeResult {
    let _card = one_at_a_time();
    let Some(runtime) = card()? else {
        return Ok(());
    };
    let weights = turbo()?;
    let model = model(&runtime, &weights, None)?;
    let manifest = weights.manifest();
    let recording = Recording::load(8, manifest.tokens.no_timestamps)?;
    let n_mels = model.dims().num_mel_bins;
    let features: Vec<WindowSource> = (0..8)
        .map(|i| Ok(recording.features(i, n_mels)?.into()))
        .collect::<ProbeResult<_>>()?;
    let aligned: Vec<_> = features
        .iter()
        .enumerate()
        .map(|(i, f)| (f.clone(), Some(recording.align(i))))
        .collect();
    let plain: Vec<_> = features.iter().map(|f| (f.clone(), None)).collect();
    let forward: Vec<usize> = (0..8).collect();
    let reverse: Vec<usize> = (0..8).rev().collect();
    let rotated: Vec<usize> = (0..8).map(|i| (i + 3) % 8).collect();
    let halves = vec![0, 4, 1, 5, 2, 6, 3, 7];
    let orders = [
        ("forward", forward.clone()),
        ("reverse", reverse),
        ("rotated", rotated),
        ("interleaved", halves),
    ];
    let mut report = Report::new("lanes");
    for (width, groups) in [(5u32, 8usize), (5, 3), (1, 8)] {
        let search = recording.search(&weights, width)?;
        let mut probe = Probe::new(
            &model,
            &weights,
            (groups, width as usize),
            (search, recording.prompt.clone()),
            true,
        )?;
        let label = format!("decode lane {groups} groups x beam {width}");
        compare_orders(&mut report, &label, &mut probe, &aligned, &orders)?;
    }
    // Language detection: a lane of one group against a lane of eight, same rules.
    let rules = language_rules(manifest, Arithmetic::F16)?;
    let detect = |groups: usize| {
        Probe::new(
            &model,
            &weights,
            (groups, 1),
            (language_search(&rules), language_prompt(manifest)),
            false,
        )
    };
    let mut one = detect(1)?;
    let mut alone = BTreeMap::new();
    for i in 0..8 {
        alone.extend(one.decode(&plain, &[i])?);
    }
    drop(one);
    let mut eight = detect(8)?;
    for (name, order) in &orders {
        let together = eight.decode(&plain, order)?;
        for (i, want) in &alone {
            report.compare((&together[i], want), |got, want| {
                format!("language detection: window {i} in a lane of 8, order {name}, vs a lane of 1: {}", describe(got, want))
            });
        }
    }
    report.finish()
}
