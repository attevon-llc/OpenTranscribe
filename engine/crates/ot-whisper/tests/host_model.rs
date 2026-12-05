//! The FP32 host reference model against O-synth-T, `transformers` 5.10.4 FP32 on the synthetic
//! Whisper (plan section 3.1; fixtures from `scripts/wn_oracle/oracle_synth_transformers.py`).
//!
//! The model is loaded from an FP32 export of the fixture checkpoint, so these tests check the
//! exporter's layout as well as the arithmetic. Every stage of input 1 must agree to a relative
//! L2 of [`STAGE_REL_L2`]; the encoder outputs of inputs 2 to 4 likewise; and the greedy tokens
//! of all eight inputs must be identical (plan section 5.6: "100% identical greedy tokens").

use std::path::{Path, PathBuf};
use std::sync::OnceLock;

use ot_whisper::export::{ExportOptions, export_whisper};
use ot_whisper::manifest::WeightDtype;
use ot_whisper::parity::compare_f32;
use ot_whisper::reference::model::{HostModel, Stages};
use ot_whisper::reference::search::{Arithmetic, LogitRules, Strategy, WindowSearch};
use ot_whisper::st::MappedSafetensors;
use ot_whisper::step::{WindowDecoder, WindowInput};
use ot_whisper::weights::ModelWeights;
use serde::Deserialize;

type TestResult<T = ()> = Result<T, Box<dyn std::error::Error>>;

/// Twice the largest relative L2 measured on 2026-12-05 (9.6e-5, the last layer's
/// cross-attention probabilities; the encoder stages are at 3e-7 to 6e-6), the rule the kernel
/// tolerances follow (plan section 3.2). A layout or arithmetic error gives order one.
const STAGE_REL_L2: f64 = 2e-4;

fn fixtures() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/synth")
}

struct Loaded {
    model: HostModel,
    weights: ModelWeights,
    _dir: tempfile::TempDir,
}

fn loaded() -> Result<&'static Loaded, String> {
    static LOADED: OnceLock<Result<Loaded, String>> = OnceLock::new();
    let load = || -> TestResult<Loaded> {
        let dir = tempfile::tempdir()?;
        let options = ExportOptions {
            dtype: WeightDtype::F32,
            repository: Some("opentranscribe/synthetic-whisper".into()),
            revision: Some("fixture".into()),
            license: "NOASSERTION".into(),
        };
        export_whisper(&fixtures().join("model"), dir.path(), &options)?;
        let weights = ModelWeights::open(dir.path())?;
        let model = HostModel::new(&weights)?;
        Ok(Loaded {
            model,
            weights,
            _dir: dir,
        })
    };
    LOADED
        .get_or_init(|| load().map_err(|e| format!("cannot load the synthetic model: {e}")))
        .as_ref()
        .map_err(Clone::clone)
}

fn features(input: usize) -> TestResult<Vec<f32>> {
    let inputs = MappedSafetensors::open(&fixtures().join("transformers/inputs.safetensors"))?;
    let (shape, all) = inputs.f32("features")?;
    let per = shape[1] * shape[2];
    Ok(all[input * per..(input + 1) * per].to_vec())
}

fn oracle() -> TestResult<MappedSafetensors> {
    Ok(MappedSafetensors::open(
        &fixtures().join("transformers/activations.safetensors"),
    )?)
}

fn check(name: &str, ours: &[f32], expected: &[f32]) -> TestResult {
    let agreement = compare_f32(ours, expected)?;
    eprintln!(
        "{name:>20}: rel_l2 {:.3e}, max_abs {:.3e}",
        agreement.rel_l2, agreement.max_abs
    );
    if agreement.rel_l2 > STAGE_REL_L2 {
        return Err(format!(
            "{name}: relative L2 {:.3e} > {STAGE_REL_L2:e}",
            agreement.rel_l2
        )
        .into());
    }
    Ok(())
}

#[derive(Deserialize)]
struct Greedy {
    sequences: Vec<Sequence>,
}

#[derive(Deserialize)]
struct Sequence {
    input: usize,
    prompt: Vec<u32>,
    tokens: Vec<u32>,
}

fn greedy_oracle() -> TestResult<Greedy> {
    let text = std::fs::read_to_string(fixtures().join("transformers/greedy.json"))?;
    Ok(serde_json::from_str(&text)?)
}

#[test]
fn every_stage_of_input_1_matches_transformers() -> TestResult {
    let Loaded { model, .. } = loaded()?;
    let oracle = oracle()?;
    let mut stages = Stages::new();
    let enc_out = model.encode(&features(1)?, Some(&mut stages))?;
    let sequence = greedy_oracle()?
        .sequences
        .into_iter()
        .find(|s| s.input == 1)
        .ok_or("no input 1")?;
    // The oracle's teacher-forced pass reads the prompt and every greedy token but the last.
    let mut forced = sequence.prompt.clone();
    forced.extend(&sequence.tokens);
    forced.pop();
    stages.extend(model.teacher_forced(&model.cross_kv(&enc_out), &forced)?);
    let expected = oracle
        .tensors()?
        .names()
        .into_iter()
        .filter(|n| n.starts_with("input1."))
        .count();
    assert_eq!(
        stages.len(),
        expected,
        "stage names differ from the oracle's"
    );
    for (name, ours) in &stages {
        let (_, want) = oracle.f32(&format!("input1.{name}"))?;
        check(name, ours, &want)?;
    }
    Ok(())
}

#[test]
fn encoder_outputs_of_inputs_2_to_4_match_transformers() -> TestResult {
    let Loaded { model, .. } = loaded()?;
    let oracle = oracle()?;
    for input in 2..=4 {
        let ours = model.encode(&features(input)?, None)?;
        let (_, want) = oracle.f32(&format!("enc_out_input{input}"))?;
        check(&format!("enc_out_input{input}"), &ours, &want)?;
    }
    Ok(())
}

#[test]
fn greedy_tokens_of_all_eight_inputs_are_identical() -> TestResult {
    let Loaded { model, weights, .. } = loaded()?;
    let manifest = weights.manifest();
    let search = WindowSearch {
        rules: LogitRules {
            special: manifest.special_tokens()?,
            suppress: manifest.suppress_tokens.clone(),
            suppress_begin: manifest.begin_suppress_tokens.clone(),
            repetition_penalty: 1.0,
            no_repeat_ngram_size: 0,
            timestamps: None,
            arithmetic: Arithmetic::F32,
        },
        strategy: Strategy::Beam {
            width: 1,
            patience: 1.0,
        },
        length_penalty: 1.0,
        // The oracle stops after 40 steps itself; CTranslate2's limit (`max_length / 2`, see
        // `search::step_limit`) would stop at 22, so the reference runs to its 224 and the
        // comparison is cut at the oracle's 40.
        max_new_tokens: None,
        max_initial_timestamp_index: 50,
        num_hypotheses: 1,
    };
    let eot = manifest.tokens.eot;
    let oracle = greedy_oracle()?;
    assert_eq!(oracle.sequences.len(), 8);
    // All eight windows in one call through the step API, as the bench and the engine call it.
    let feats = oracle
        .sequences
        .iter()
        .map(|s| features(s.input))
        .collect::<TestResult<Vec<_>>>()?;
    let windows: Vec<WindowInput<'_>> = oracle
        .sequences
        .iter()
        .zip(&feats)
        .map(|(s, f)| WindowInput {
            features: f,
            prompt: &s.prompt,
        })
        .collect();
    let results = (&*model).decode(&windows, &search)?;
    assert_eq!(results.len(), oracle.sequences.len());
    for (sequence, result) in oracle.sequences.iter().zip(&results) {
        let ours = &result.hypotheses.first().ok_or("no hypothesis")?.tokens;
        // The oracle keeps the end token; the search result does not. Without one, the oracle
        // hit its 40-step cap and only that prefix is defined.
        let (want, ended) = match sequence.tokens.split_last() {
            Some((last, rest)) if *last == eot => (rest, true),
            _ => (sequence.tokens.as_slice(), false),
        };
        let ours = if ended {
            ours.as_slice()
        } else {
            &ours[..want.len().min(ours.len())]
        };
        assert_eq!(ours, want, "input {}", sequence.input);
    }
    Ok(())
}
