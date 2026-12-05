//! The alignment kernels' logic and host reference on a CPU.
//!
//! - `walign_post`'s median-of-7 sorting network (the kernel's own file, included) on all 5,040
//!   orderings of seven distinct values and on every multiset of three values, and its reflect
//!   padding against CTranslate2's formula.
//! - `reference::align` against O-synth-C (`fixtures/synth/ct2/align.json`, CTranslate2 4.8.4
//!   FP32 `align` on the synthetic model): the host model's teacher-forced attention through
//!   [`post`] gives the same DTW path, and [`token_prob`] the same text-token probabilities.

#[path = "../../../kernels/ot-whisper-kernels/src/walign/median.rs"]
mod median;

use std::path::{Path, PathBuf};

use ot_whisper::export::{ExportOptions, export_whisper};
use ot_whisper::manifest::WeightDtype;
use ot_whisper::reference::align::{AlignItem, post, token_prob};
use ot_whisper::reference::model::HostModel;
use ot_whisper::reference::search::Arithmetic;
use ot_whisper::st::MappedSafetensors;
use ot_whisper::weights::ModelWeights;
use serde::Deserialize;

fn permutations(items: &mut Vec<f32>, k: usize, out: &mut Vec<Vec<f32>>) {
    if k == items.len() {
        out.push(items.clone());
        return;
    }
    for i in k..items.len() {
        items.swap(k, i);
        permutations(items, k + 1, out);
        items.swap(k, i);
    }
}

#[test]
fn the_sorting_network_gives_the_median_of_every_ordering_and_of_ties() {
    let mut all = Vec::new();
    permutations(&mut vec![-3.0, -1.5, 0.0, 0.25, 1.0, 2.0, 7.5], 0, &mut all);
    assert_eq!(all.len(), 5_040);
    for v in &all {
        assert_eq!(
            median::median7(v.as_slice().try_into().unwrap()),
            0.25,
            "{v:?}"
        );
    }
    for code in 0..3usize.pow(7) {
        let v: Vec<f32> = (0..7)
            .map(|d| [-1.0, 0.0, 1.0][code / 3usize.pow(d) % 3])
            .collect();
        let mut sorted = v.clone();
        sorted.sort_by(f32::total_cmp);
        assert_eq!(
            median::median7(v.as_slice().try_into().unwrap()),
            sorted[3],
            "{v:?}"
        );
    }
}

#[test]
fn reflect_padding_is_ctranslate2s() {
    for depth in 4..12usize {
        for j in 0..depth {
            for k in -3isize..=3 {
                let mut read = (j as isize + k).unsigned_abs();
                if read >= depth {
                    read = depth - (read - depth) - 2;
                }
                assert_eq!(median::reflect(j, k, depth), read);
            }
        }
    }
    assert_eq!(median::RANK, 3);
}

#[derive(Deserialize)]
struct AlignOracle {
    median_filter_width: usize,
    alignments: Vec<AlignCase>,
}

#[derive(Deserialize)]
struct AlignCase {
    variant: String,
    input: usize,
    start_sequence: Vec<u32>,
    text_tokens: Vec<u32>,
    num_frames: usize,
    alignments: Vec<[usize; 2]>,
    text_token_probs: Vec<f32>,
}

/// Twice the largest difference measured on 2026-12-05 (5.6e-4 of 203 probabilities; the median
/// is below 1e-6). The logits are the FP32 host model's, which agrees with `transformers` to a
/// relative L2 of 2e-4 (`tests/host_model.rs`), not CTranslate2's own, so the bound is the
/// models' disagreement; the softmax itself is `no_speech_prob`'s, which replays CTranslate2's
/// recorded values to 1e-4 on its own logits (`tests/ct2_search.rs`).
const TOKEN_PROB_ABS: f32 = 1.2e-3;

/// DTW paths that may differ from CTranslate2's, with the most pairs that may differ. Measured
/// 2026-12-05: in the hotwords case the diagonal and the horizontal cost into cell (17, 418)
/// differ by 4.3e-6 (-3.7839456 against -3.7839413), below the disagreement of the host model
/// and CTranslate2's FP32 run, so the step there is a tie and one pair of 1,500 moves. Every
/// other case is identical pair for pair.
const KNOWN_TIES: &[(&str, usize, usize)] = &[("hotwords", 1, 2)];

fn fixtures() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/synth")
}

/// CTranslate2's `negative_dtw` (`src/dtw.cc` at v4.8.4) over a `[n][m]` matrix. A test port:
/// LN-C4's `dtw.rs` is the runtime's.
fn negative_dtw(x: &[f32], n: usize, m: usize) -> Vec<[usize; 2]> {
    let mut cost = vec![vec![f32::INFINITY; m + 1]; n + 1];
    let mut trace = vec![vec![-1i8; m + 1]; n + 1];
    cost[0][0] = 0.0;
    for j in 1..=m {
        for i in 1..=n {
            let (c0, c1, c2) = (cost[i - 1][j - 1], cost[i - 1][j], cost[i][j - 1]);
            let (c, t) = if c0 < c1 && c0 < c2 {
                (c0, 0)
            } else if c1 < c0 && c1 < c2 {
                (c1, 1)
            } else {
                (c2, 2)
            };
            cost[i][j] = -x[(i - 1) * m + (j - 1)] + c;
            trace[i][j] = t;
        }
    }
    trace[0].fill(2);
    for row in &mut trace {
        row[0] = 1;
    }
    let (mut i, mut j) = (n, m);
    let mut path = Vec::new();
    while i > 0 || j > 0 {
        path.push([i.wrapping_sub(1), j.wrapping_sub(1)]);
        match trace[i][j] {
            0 => (i, j) = (i - 1, j - 1),
            1 => i -= 1,
            _ => j -= 1,
        }
    }
    path.reverse();
    path
}

#[test]
fn the_reference_gives_ctranslate2s_alignment_path_and_token_probabilities() {
    let dir = tempfile::tempdir().unwrap();
    let options = ExportOptions {
        dtype: WeightDtype::F32,
        repository: Some("opentranscribe/synthetic-whisper".into()),
        revision: Some("fixture".into()),
        license: "NOASSERTION".into(),
    };
    export_whisper(&fixtures().join("model"), dir.path(), &options).unwrap();
    let weights = ModelWeights::open(dir.path()).unwrap();
    let manifest = weights.manifest().clone();
    let model = HostModel::new(&weights).unwrap();
    let inputs =
        MappedSafetensors::open(&fixtures().join("transformers/inputs.safetensors")).unwrap();
    let (shape, features) = inputs.f32("features").unwrap();
    let per = shape[1] * shape[2];
    let text = std::fs::read_to_string(fixtures().join("ct2/align.json")).unwrap();
    let oracle: AlignOracle = serde_json::from_str(&text).unwrap();
    assert_eq!(oracle.median_filter_width, 7);
    let t = manifest.tokens;
    let frames_total = model.dims().max_source_positions;
    let heads = manifest.alignment_heads.len();
    for case in &oracle.alignments {
        let enc = model
            .encode(&features[case.input * per..(case.input + 1) * per], None)
            .unwrap();
        let mut sequence = case.start_sequence.clone();
        sequence.push(t.no_timestamps);
        sequence.extend(&case.text_tokens);
        sequence.push(t.eot);
        let stages = model
            .teacher_forced(&model.cross_kv(&enc), &sequence)
            .unwrap();
        let n = sequence.len();
        let layer_heads = model.dims().decoder_attention_heads;
        // `dec_cross_attn<l>` is `[heads][tokens][frames]`; the kernels' capture is
        // `[tokens][alignment heads][frames]`.
        let mut probs = vec![0.0f32; n * heads * frames_total];
        for (a, [layer, head]) in manifest.alignment_heads.iter().enumerate() {
            let attn = &stages[&format!("dec_cross_attn{layer}")];
            assert_eq!(attn.len(), layer_heads * n * frames_total);
            for i in 0..n {
                let src = (head * n + i) * frames_total;
                let dst = (i * heads + a) * frames_total;
                probs[dst..dst + frames_total].copy_from_slice(&attn[src..src + frames_total]);
            }
        }
        let item = AlignItem {
            tokens: n,
            first: case.start_sequence.len(),
            frames: case.num_frames / 2,
        };
        let matrix = post(&probs, heads, frames_total, item, Arithmetic::F32).unwrap();
        assert_eq!(item.rows(), case.text_tokens.len() + 1);
        let path = negative_dtw(&matrix, item.rows(), item.frames);
        let differing = path
            .iter()
            .zip(&case.alignments)
            .filter(|(a, b)| a != b)
            .count();
        let allowed = KNOWN_TIES
            .iter()
            .find(|(variant, input, _)| *variant == case.variant && *input == case.input)
            .map_or(0, |tie| tie.2);
        assert_eq!(
            path.len(),
            case.alignments.len(),
            "{} input {}",
            case.variant,
            case.input
        );
        assert!(
            differing <= allowed,
            "{} input {}: {differing} of {} pairs differ",
            case.variant,
            case.input,
            path.len()
        );
        let logits = &stages["logits"];
        let vocab = logits.len() / n;
        for (k, want) in case.text_token_probs.iter().enumerate() {
            let i = item.first + k;
            let got = token_prob(
                &logits[i * vocab..(i + 1) * vocab],
                sequence[i + 1],
                t.eot,
                Arithmetic::F32,
            );
            assert!(
                (got - want).abs() <= TOKEN_PROB_ABS,
                "{} input {} token {k}: {got} vs {want}",
                case.variant,
                case.input
            );
        }
    }
}

#[test]
fn a_window_without_frames_aligns_nothing_and_a_short_one_skips_the_filter() {
    let item = AlignItem {
        tokens: 5,
        first: 2,
        frames: 0,
    };
    assert_eq!(
        post(&vec![0.5; 5 * 2 * 8], 2, 8, item, Arithmetic::F32).unwrap(),
        Vec::<f32>::new()
    );
    let item = AlignItem { frames: 3, ..item };
    let probs: Vec<f32> = (0..5 * 2 * 8).map(|i| ((i * 7 % 11) + 1) as f32).collect();
    let out = post(&probs, 2, 8, item, Arithmetic::F32).unwrap();
    assert_eq!(out.len(), item.rows() * 3);
}
