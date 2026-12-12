//! The bias in the cuBLASLt epilogue (GPU speed plan W3) against the form it replaced: the
//! bias written into the output by `wenc_fill_bias`, then the product accumulated onto it with
//! β = 1 (PyTorch's `addmm`). Declared by `tests/batch_invariance_gpu.rs`, which holds the model
//! loader, the product list ([`cases`]) and the report these probes use; run as it is
//! (`--test batch_invariance_gpu`). Whether the epilogue form gives the same bits is a question
//! of the algorithm, not of the add (`ot_whisper::cuda::gemm`, "Numerics"), so each probe says
//! which products it covers and names every one that differs.
//!
//! - `bias_epilogue_matches_fill_and_accumulate`: for every encoder and decoder product of
//!   turbo, at the batch sizes of the plan (the encoder at 1, 8 and 16 windows, 16 being the
//!   largest batch class; the decoder at 1, 8, 32 and 40 rows), `DeviceModel::linear` against
//!   the form it replaced, fill + accumulate under the bare product's own plan, bit for bit,
//!   naming the form each product runs in (`ot_whisper::cuda::bias_form`).
//! - `a_pinned_algorithm_carries_over_to_the_bias_epilogue`: with a tune volume, the algorithm a
//!   product ran with before (no epilogue) is the one its epilogue key takes, which is what keeps
//!   the bits the model had. A product whose pinned algorithm cuBLASLt refuses with the epilogue
//!   is named: it changed algorithm, and the wave judges that one by tokens and WER.
//! - `the_bias_epilogue_adds_no_launch`: the captured graph of a biased product in the epilogue
//!   form has as many nodes as the bare product, one fewer than the fill and accumulate form; a
//!   product kept in the fill form has that form's.

#![expect(
    unsafe_code,
    reason = "a graph capture to count its nodes; the SAFETY notes state the buffer contract"
)]

use std::collections::BTreeMap;

use cudakit::cudarc::driver::sys::cuGraphGetNodes;
use cudakit::{MatmulAlgo, Scale};
use ot_whisper::cuda::DeviceError;
use ot_whisper::cuda::bias_form::BiasForm;
use ot_whisper::cuda::gemm::{Layer, f16_product};
use ot_whisper::cuda::rows::Site;

use super::{ProbeResult, Report, Rng, card, cases, model, one_at_a_time, turbo};

/// Encoder windows and decoder rows the equality probe runs at.
const ENCODER_WINDOWS: [usize; 3] = [1, 8, 16];
const DECODER_ROWS: [usize; 4] = [1, 8, 32, 40];

fn rows_of(site: Site, unit: usize) -> Vec<usize> {
    match site {
        Site::Encoder => ENCODER_WINDOWS.iter().map(|w| w * unit).collect(),
        _ => DECODER_ROWS.to_vec(),
    }
}

#[test]
fn bias_epilogue_matches_fill_and_accumulate() -> ProbeResult {
    let _card = one_at_a_time();
    let Some(runtime) = card()? else {
        return Ok(());
    };
    let weights = turbo()?;
    let model = model(&runtime, &weights, None)?;
    let (gpu, stream) = (runtime.gpu(), runtime.stream());
    let mut report = Report::new("bias-epilogue-equals-fill");
    let mut rng = Rng::new(21);
    for case in cases(&model)? {
        let (n, k) = (case.b.len(), case.w.len() / case.b.len());
        for rows in rows_of(case.site, case.unit) {
            let x = stream.clone_htod(&rng.f16s(rows * k, 0.5))?;
            let mut got = stream.alloc_zeros::<u16>(rows * n)?;
            let layer = Layer {
                w: &case.w,
                b: Some(&case.b),
            };
            model.linear(
                (case.site, rows),
                &x.as_view(),
                layer,
                &mut got.as_view_mut(),
            )?;
            // The old form: the bias filled in, then the bare product's own plan with β = 1.
            let plain = model.product_plan(case.site, f16_product(rows, n, k, false))?;
            let form = model.bias_form(case.site, n, k);
            let what = || format!("{} [{n}x{k}] at {rows} rows ({form:?})", case.label);
            eprintln!("BI-PROBE bias form {}", what());
            let mut want = stream.alloc_zeros::<u16>(rows * n)?;
            model
                .glue()
                .fill_bias(stream, &mut want.as_view_mut(), &case.b, n)?;
            gpu.matmul(&plain, Scale::ACCUMULATE, &x, &case.w, &mut want)?;
            report.bits(what, &stream.clone_dtoh(&got)?, &stream.clone_dtoh(&want)?);
        }
    }
    report.finish()
}

#[test]
fn a_pinned_algorithm_carries_over_to_the_bias_epilogue() -> ProbeResult {
    let _card = one_at_a_time();
    let Some(runtime) = card()? else {
        return Ok(());
    };
    let weights = turbo()?;
    let volume = tempfile::tempdir()?;
    let mut report = Report::new("bias-epilogue-pinned-algorithm");
    // What each product ran with before: the tune file of a model that planned it with no
    // epilogue, as a model of the previous build wrote it.
    let mut before: BTreeMap<String, MatmulAlgo> = BTreeMap::new();
    {
        let old = model(&runtime, &weights, Some(volume.path()))?;
        for case in cases(&old)? {
            let (n, k) = (case.b.len(), case.w.len() / case.b.len());
            for rows in rows_of(case.site, case.unit) {
                let plan = old.product_plan(case.site, f16_product(rows, n, k, false))?;
                before
                    .entry(format!("{:?} {} [{n}x{k}]", case.site, case.label))
                    .or_insert(plan.algo());
            }
        }
        report.equal(
            || "the tune file was not written".into(),
            &old.save_tuning()?,
            &true,
        );
    }
    let new = model(&runtime, &weights, Some(volume.path()))?;
    for case in cases(&new)? {
        let (n, k) = (case.b.len(), case.w.len() / case.b.len());
        let name = format!("{:?} {} [{n}x{k}]", case.site, case.label);
        for rows in rows_of(case.site, case.unit) {
            let plan = new.product_plan(case.site, f16_product(rows, n, k, true))?;
            report.equal(
                || format!("{name} at {rows} rows ran a different algorithm with the epilogue"),
                &Some(plan.algo()),
                &before.get(&name).copied(),
            );
        }
    }
    report.finish()
}

/// Nodes of the graph captured from `enqueue`: the launches of one replay.
fn nodes(
    gpu: &cudakit::Gpu,
    enqueue: impl FnOnce() -> Result<(), DeviceError>,
) -> ProbeResult<usize> {
    // SAFETY: every buffer `enqueue` touches is allocated by the caller before the call and
    // kept until the graph is dropped at the end of this function, which never launches it.
    let graph = unsafe { gpu.capture_nonempty(enqueue) }?;
    let mut count = 0usize;
    // SAFETY: a null node array asks only for the count; the graph handle is live.
    unsafe {
        cuGraphGetNodes(
            graph.as_cuda().cu_graph(),
            std::ptr::null_mut(),
            &raw mut count,
        )
    }
    .result()?;
    Ok(count)
}

#[test]
fn the_bias_epilogue_adds_no_launch() -> ProbeResult {
    let _card = one_at_a_time();
    let Some(runtime) = card()? else {
        return Ok(());
    };
    let weights = turbo()?;
    let model = model(&runtime, &weights, None)?;
    let (gpu, stream) = (runtime.gpu(), runtime.stream());
    let mut report = Report::new("bias-epilogue-launches");
    let mut rng = Rng::new(33);
    for case in cases(&model)? {
        let (n, k) = (case.b.len(), case.w.len() / case.b.len());
        let rows = match case.site {
            Site::Encoder => case.unit,
            _ => 40,
        };
        let x = stream.clone_htod(&rng.f16s(rows * k, 0.5))?;
        let mut y = stream.alloc_zeros::<u16>(rows * n)?;
        let layer = Layer {
            w: &case.w,
            b: Some(&case.b),
        };
        // Planned and run once outside the capture, as the lane's eager step does.
        model.linear((case.site, rows), &x.as_view(), layer, &mut y.as_view_mut())?;
        let algo = model
            .product_plan(case.site, f16_product(rows, n, k, true))?
            .algo();
        let bare = gpu.matmul_plan_with(f16_product(rows, n, k, false), algo)?;
        stream.synchronize()?;
        let form = model.bias_form(case.site, n, k);
        let fused = nodes(gpu, || {
            model.linear((case.site, rows), &x.as_view(), layer, &mut y.as_view_mut())
        })?;
        let alone = nodes(gpu, || {
            gpu.matmul(&bare, Scale::OVERWRITE, &x, &case.w, &mut y)?;
            Ok(())
        })?;
        let filled = nodes(gpu, || {
            model
                .glue()
                .fill_bias(stream, &mut y.as_view_mut(), &case.b, n)?;
            gpu.matmul(&bare, Scale::ACCUMULATE, &x, &case.w, &mut y)?;
            Ok(())
        })?;
        eprintln!(
            "BI-PROBE launches {} [{n}x{k}] at {rows} rows ({form:?}): linear {fused}, bare {alone}, fill + accumulate {filled}",
            case.label
        );
        let want = match form {
            Some(BiasForm::Epilogue) => alone,
            Some(BiasForm::Fill) => filled,
            None => 0,
        };
        report.equal(
            || {
                format!(
                    "{} ({form:?}): linear {fused} nodes, its form {want}",
                    case.label
                )
            },
            &fused,
            &want,
        );
        report.equal(
            || {
                format!(
                    "{}: fill + accumulate {filled} nodes, not {} + 1",
                    case.label, alone
                )
            },
            &filled,
            &(alone + 1),
        );
    }
    report.finish()
}
