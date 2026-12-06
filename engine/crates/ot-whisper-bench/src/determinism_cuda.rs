//! `ot-whisper-bench determinism --device cuda`: contract BI-1 on the CUDA decode lane (plan
//! `docs/design/v080_whisper_loader_and_batch_invariance_plan.md` sections 4 and 7.4).
//!
//! The windows of one recording's dump are decoded again and again with everything the contract
//! says must not matter changed: the lane's group count, the order windows are admitted in (a
//! different refill order and group slot for each window), and where the features come from (the
//! PCM on the device, or featurised on the host and uploaded, as when the PCM arena has no room).
//! Each run is compared with the first run's on **raw bits**: tokens, the hypothesis score and the
//! alignment matrix with its token probabilities. A share below 1.0 is a failure; the report
//! names the windows.

use std::path::PathBuf;
use std::sync::Arc;

use ot_whisper::cuda::{CudaLane, DeviceModel, StepLaunch};
use ot_whisper::input::WindowSource;
use ot_whisper::lane::{AlignRequest, LaneRules, LaneShape};
use ot_whisper::mel::device::host_features;
use ot_whisper::observe::NoObserver;
use ot_whisper::weights::ModelWeights;

use crate::determinism::{DeterminismError, Report, Row};
use crate::lane_run::{CUDA_DEVICE, Decoded, Windows, batched_search, decode};
use crate::transcribe::device_pcm::{self, BenchPcm};
use crate::transcribe::{dump, words};
use ot_whisper::reference::search::Arithmetic;

/// What the CUDA leg asks for.
#[derive(Debug, Clone)]
pub(crate) struct Args {
    /// Exported model directory.
    pub model: PathBuf,
    /// The oracle's `windows/` directory.
    pub windows: PathBuf,
    /// The recording to decode.
    pub recording: String,
    /// Group counts to run; the first is the reference run.
    pub groups: Vec<usize>,
    /// Beam widths to run (1 is greedy).
    pub beams: Vec<usize>,
    /// Decode only the first this many windows.
    pub limit: Option<usize>,
    /// Steps per check of the lane.
    pub steps_per_check: usize,
}

/// How a run admits its windows and where their features come from.
#[derive(Clone, Copy)]
struct Variant {
    groups: usize,
    order: &'static str,
    host_features: bool,
}

/// Window indices in the order a variant admits them: `forward`, `reverse`, or `rotated` by a
/// third of the windows (different neighbours and a different group slot for each).
fn order_of(name: &str, n: usize) -> Vec<usize> {
    match name {
        "reverse" => (0..n).rev().collect(),
        "rotated" => (0..n).map(|i| (i + n / 3 + 1) % n.max(1)).collect(),
        _ => (0..n).collect(),
    }
}

/// Windows of `a` whose decode is not bit-identical to `b`'s.
fn differing(a: &[Decoded], b: &[Decoded]) -> Vec<usize> {
    (0..a.len())
        .filter(|&i| {
            a[i].tokens != b[i].tokens
                || a[i].score.to_bits() != b[i].score.to_bits()
                || a[i].alignment != b[i].alignment
        })
        .collect()
}

fn lowest(rows: &[Row], orders: &[&str]) -> Option<f64> {
    rows.iter()
        .filter(|r| orders.contains(&r.order))
        .map(|r| r.share)
        .reduce(f64::min)
}

/// Everything a run decodes from, built once.
struct Inputs<'a> {
    weights: &'a ModelWeights,
    prompt: &'a [u32],
    requests: &'a [AlignRequest],
    /// The windows as device PCM, as the arena serves them.
    device: Vec<WindowSource>,
    /// The windows featurised on the host and uploaded, as when the arena has no room.
    host: Vec<WindowSource>,
    suppress: &'a [u32],
    suppress_blank: bool,
}

/// One beam width's runs: every variant, each compared with the first.
fn beam_rows(
    model: &DeviceModel<'_>,
    inputs: &Inputs<'_>,
    args: &Args,
    beam: usize,
) -> Result<Vec<Row>, DeterminismError> {
    let max_groups = args.groups.iter().copied().max().unwrap_or(1);
    let manifest = inputs.weights.manifest();
    let input =
        |e: &dyn std::fmt::Display| DeterminismError::Input(args.model.clone(), e.to_string());
    let search = batched_search(
        manifest,
        inputs.suppress.to_vec(),
        inputs.suppress_blank,
        (beam, None),
        Arithmetic::F16,
    )
    .map_err(|e| input(&e))?;
    let mut variants: Vec<Variant> = args
        .groups
        .iter()
        .map(|&groups| Variant {
            groups,
            order: "forward",
            host_features: false,
        })
        .collect();
    for order in ["reverse", "rotated"] {
        variants.push(Variant {
            groups: max_groups,
            order,
            host_features: false,
        });
    }
    variants.push(Variant {
        groups: max_groups,
        order: "host-upload",
        host_features: true,
    });
    let heads = &manifest.alignment_heads;
    let n = inputs.device.len();
    let mut rows = Vec::new();
    let mut reference: Option<Vec<Decoded>> = None;
    for v in variants {
        let shape = LaneShape::of_model(&manifest.dims, v.groups, beam).aligning(heads.len());
        let lane = CudaLane::new(
            model,
            shape,
            &LaneRules::of(&search.rules),
            StepLaunch::Graphs,
        )?
        .with_alignment(heads)?
        .with_device_input()?;
        let order = order_of(v.order, n);
        let windows = Windows {
            inputs: if v.host_features {
                &inputs.host
            } else {
                &inputs.device
            },
            order: &order,
            prompt: inputs.prompt,
            search: &search,
            align: Some(inputs.requests),
        };
        let decoded = decode(lane, windows, args.steps_per_check)?;
        let base = reference.get_or_insert_with(|| decoded.clone());
        let differs = differing(&decoded, base);
        rows.push(Row {
            beam,
            groups: v.groups,
            order: v.order,
            identical: n - differs.len(),
            share: (n - differs.len()) as f64 / n.max(1) as f64,
            differing: differs,
        });
    }
    Ok(rows)
}

/// Runs the leg.
///
/// # Errors
///
/// [`DeterminismError`] for unreadable inputs, empty group or beam lists, a refused card and lane
/// failures.
pub(crate) fn run(args: &Args) -> Result<Report, DeterminismError> {
    if args.groups.is_empty() || args.beams.is_empty() {
        return Err(DeterminismError::Usage(
            "--groups and --beam need at least one value",
        ));
    }
    let input =
        |e: &dyn std::fmt::Display| DeterminismError::Input(args.model.clone(), e.to_string());
    let weights = ModelWeights::open(&args.model).map_err(|e| input(&e))?;
    let mut file = dump::read(&args.windows.join(&args.recording))?;
    if let Some(limit) = args.limit {
        file.doc.windows.truncate(limit);
    }
    let special = weights.manifest().special_tokens().map_err(|e| input(&e))?;
    let requests =
        words::align_requests(&file.doc.prompt, special.no_timestamps, &file.doc.windows)
            .map_err(|e| input(&e))?;
    let runtime = crate::gpu::open_runtime()?;
    let model = DeviceModel::new(&runtime, &weights)?;
    let uploaded = Arc::new(BenchPcm::upload(&runtime, &file.pcm, &NoObserver)?);
    let mel = model.device_mel().map_err(|e| input(&e))?;
    let pcm: Vec<Vec<i16>> = file
        .doc
        .windows
        .iter()
        .map(|w| file.window_pcm(w))
        .collect();
    let inputs = Inputs {
        weights: &weights,
        prompt: &file.doc.prompt,
        requests: &requests,
        device: device_pcm::windows(&uploaded, &file.doc.windows),
        host: host_features(&runtime, &mel, &pcm)
            .map_err(|e| input(&e))?
            .into_iter()
            .map(|f| Arc::<[f32]>::from(f).into())
            .collect(),
        suppress: &file.doc.suppress_tokens,
        suppress_blank: file.doc.suppress_blank,
    };
    let mut rows = Vec::new();
    for &beam in &args.beams {
        rows.extend(beam_rows(&model, &inputs, args, beam)?);
    }
    Ok(Report {
        schema: "ot-wn-determinism/v1",
        device: CUDA_DEVICE,
        model: args.model.display().to_string(),
        windows: inputs.device.len(),
        g1_vs_g8_identity: lowest(&rows, &["forward"]),
        refill_identity: lowest(&rows, &["reverse", "rotated"]),
        fallback_identity: lowest(&rows, &["host-upload"]),
        rows,
    })
}

#[cfg(test)]
mod tests {
    use super::{differing, order_of};
    use crate::lane_run::Decoded;

    fn decoded(tokens: &[u32], score: f32) -> Decoded {
        Decoded {
            tokens: tokens.to_vec(),
            score,
            alignment: None,
        }
    }

    #[test]
    fn every_order_is_a_permutation_and_they_differ() {
        for name in ["forward", "reverse", "rotated"] {
            let mut order = order_of(name, 10);
            order.sort_unstable();
            assert_eq!(order, (0..10).collect::<Vec<_>>(), "{name}");
        }
        assert_ne!(order_of("forward", 10), order_of("reverse", 10));
        assert_ne!(order_of("forward", 10), order_of("rotated", 10));
        assert_eq!(order_of("rotated", 0), Vec::<usize>::new());
    }

    #[test]
    fn a_score_one_bit_apart_is_a_difference() {
        let a = [decoded(&[1, 2], 0.5), decoded(&[3], -1.0)];
        let mut b = a.clone();
        assert!(differing(&a, &b).is_empty());
        b[1].score = f32::from_bits((-1.0f32).to_bits() + 1);
        assert_eq!(differing(&a, &b), vec![1]);
        b[0].tokens.push(9);
        assert_eq!(differing(&a, &b), vec![0, 1]);
    }
}
