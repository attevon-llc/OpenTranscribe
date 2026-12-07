//! `assigned_segments_equal_python`: the job pipeline's `ASSIGNED` assembly (the request's
//! options, the wire types, the assembly crate) returns what the Python finalize stage produced
//! on the committed goldens (`backend/tests/fixtures/engine_assembly/`, made by
//! `scripts/engine_fixtures/gen_assembly_goldens.py`).
//!
//! The crate-level port is held to the same goldens in `ot-engine-assemble`; this test holds the
//! wiring: a smoothing preset sent as `SmoothingOptions` must give the Python's `finalized_on`,
//! one sent disabled its `finalized_off`.

#![expect(
    clippy::expect_used,
    clippy::panic,
    reason = "tests assert by panicking"
)]

use std::path::{Path, PathBuf};

use ot_engine_assemble::PunktTokenizer;
use ot_engine_proto::v1 as pb;
use ot_engine_server::jobs::assigned::{AssemblyPlan, assign};
use serde_json::Value;

fn repo_root() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..")
}

fn golden_dir() -> PathBuf {
    repo_root().join("backend/tests/fixtures/engine_assembly")
}

fn read(path: &Path) -> Value {
    let text = std::fs::read_to_string(path)
        .unwrap_or_else(|e| panic!("cannot read {}: {e}", path.display()));
    serde_json::from_str(&text).unwrap_or_else(|e| panic!("cannot parse {}: {e}", path.display()))
}

fn f(v: &Value) -> f64 {
    v.as_f64().unwrap_or(f64::NAN)
}

fn s(v: &Value) -> String {
    v.as_str().unwrap_or_default().to_owned()
}

fn segments_of(raw: &Value) -> Vec<pb::Segment> {
    raw.as_array()
        .expect("segments")
        .iter()
        .map(|seg| pb::Segment {
            text: s(&seg["text"]),
            start_s: f(&seg["start"]),
            end_s: f(&seg["end"]),
            words: seg["words"]
                .as_array()
                .expect("words")
                .iter()
                .map(|w| pb::Word {
                    word: s(&w["word"]),
                    start_s: f(&w["start"]),
                    end_s: f(&w["end"]),
                    probability: f(&w["probability"]),
                })
                .collect(),
        })
        .collect()
}

fn records_of(turns: &Value) -> Vec<pb::DiarizeRecord> {
    turns
        .as_array()
        .expect("turns")
        .iter()
        .map(|t| pb::DiarizeRecord {
            start_s: f(&t["start"]),
            end_s: f(&t["end"]),
            speaker: s(&t["speaker"]),
        })
        .collect()
}

/// The raw segments and turns of a case; the two Karpathy cases name a frozen raw inference.
fn input_of(input: &Value) -> (Vec<pb::Segment>, Vec<pb::DiarizeRecord>) {
    match input.get("source").and_then(|src| src["rawinfer"].as_str()) {
        Some(path) => {
            let frozen = read(&repo_root().join(path));
            (
                segments_of(&frozen["raw_segments"]),
                records_of(&frozen["diarize_records"]),
            )
        }
        None => (
            segments_of(&input["raw_segments"]),
            records_of(&input["turns"]),
        ),
    }
}

fn smoothing_of(preset: &Value, enabled: bool) -> pb::SmoothingOptions {
    pb::SmoothingOptions {
        enabled,
        max_island_words: u32::try_from(preset["max_island_words"].as_u64().expect("words"))
            .expect("fits"),
        max_island_duration_s: f(&preset["max_island_duration"]),
        min_flank_words: u32::try_from(preset["min_flank_words"].as_u64().expect("flank"))
            .expect("fits"),
        min_silent_gap_s: f(&preset["min_silent_gap"]),
        margin_threshold: f(&preset["margin_threshold"]),
    }
}

fn punkt() -> PunktTokenizer {
    let model = |root: PathBuf| root.join("tokenizers/punkt_tab/english");
    let mut candidates: Vec<PathBuf> = std::env::var_os("OT_PUNKT_PARAMS_DIR")
        .map(PathBuf::from)
        .into_iter()
        .collect();
    if let Some(paths) = std::env::var_os("NLTK_DATA") {
        candidates.extend(std::env::split_paths(&paths).map(model));
    }
    if let Some(home) = std::env::var_os("HOME") {
        candidates.push(model(Path::new(&home).join("nltk_data")));
    }
    let dir = candidates
        .iter()
        .find(|dir| dir.join("ortho_context.tab").is_file())
        .unwrap_or_else(|| {
            panic!("the NLTK punkt_tab English model is not installed; looked in {candidates:?}")
        });
    PunktTokenizer::from_dir(dir).expect("the punkt model loads")
}

fn same(a: f64, b: f64) -> bool {
    a == b || (a.is_nan() && b.is_nan())
}

/// The first difference between the engine's segments and one golden stage, margins aside (they
/// never leave the engine).
fn first_difference(got: &[pb::AssignedSegment], want: &Value) -> Option<String> {
    let want = want.as_array().expect("stage");
    if got.len() != want.len() {
        return Some(format!(
            "segment count: got {}, want {}",
            got.len(),
            want.len()
        ));
    }
    for (i, (g, w)) in got.iter().zip(want).enumerate() {
        let (text, speaker) = (s(&w["text"]), s(&w["speaker"]));
        if g.text != text || g.speaker != speaker {
            return Some(format!(
                "segment {i}: got {:?}/{:?}, want {text:?}/{speaker:?}",
                g.text, g.speaker
            ));
        }
        if !same(g.start_s, f(&w["start"])) || !same(g.end_s, f(&w["end"])) {
            return Some(format!("segment {i} times: got {}..{}", g.start_s, g.end_s));
        }
        let words = w["words"].as_array().expect("words");
        if g.words.len() != words.len() {
            return Some(format!("segment {i} word count: got {}", g.words.len()));
        }
        for (k, (gw, ww)) in g.words.iter().zip(words).enumerate() {
            // `[word, start, end, probability, speaker, margin]`
            let ok = gw.word == s(&ww[0])
                && same(gw.start_s, f(&ww[1]))
                && same(gw.end_s, f(&ww[2]))
                && same(gw.probability, f(&ww[3]))
                && gw.speaker == s(&ww[4]);
            if !ok {
                return Some(format!("segment {i} word {k}: got {gw:?}, want {ww}"));
            }
        }
    }
    None
}

fn plan(preset: &Value, enabled: bool) -> AssemblyPlan {
    AssemblyPlan::from_request(Some(&pb::AssemblyOptions {
        mode: pb::AssemblyMode::Assigned.into(),
        smoothing: Some(smoothing_of(preset, enabled)),
        ..Default::default()
    }))
    .expect("a valid plan")
}

#[test]
fn assigned_segments_equal_python() {
    let tokenizer = punkt();
    let mut names: Vec<String> = std::fs::read_dir(golden_dir())
        .expect("the golden directory")
        .filter_map(|e| {
            e.ok()?
                .file_name()
                .to_str()?
                .strip_suffix(".in.json")
                .map(String::from)
        })
        .collect();
    names.sort();
    let mut checked = 0;
    for name in names {
        let input = read(&golden_dir().join(format!("{name}.in.json")));
        // The engine assigns by word; a case that exercises segment granularity is the Python
        // external-transcript path, which the engine does not serve.
        if input["granularity"] != "word" {
            continue;
        }
        let out = read(&golden_dir().join(format!("{name}.out.json")));
        let (segments, records) = input_of(&input);
        for (stage, enabled) in [("finalized_off", false), ("finalized_on", true)] {
            let plan = plan(&input["smoothing_on"], enabled);
            let got = assign(&plan, &segments, &records, Some(&tokenizer))
                .expect("the goldens hold finite times");
            if let Some(diff) = first_difference(&got, &out["stages"][stage]) {
                panic!("{name} / {stage}: {diff}");
            }
        }
        checked += 1;
    }
    assert!(checked >= 15, "only {checked} word-granularity cases");
}

#[test]
fn an_unset_assembly_is_raw_with_the_python_defaults() {
    let plan = AssemblyPlan::from_request(None).expect("a plan");
    assert!(!plan.assigned && plan.deduplicate && !plan.drop_fillers);
    assert!(plan.smoothing.enabled && plan.smoothing.max_island_words == 3);
}

#[test]
fn a_smoothing_value_that_is_not_a_number_is_refused() {
    for bad in [f64::NAN, -1.0, f64::INFINITY] {
        let options = pb::AssemblyOptions {
            mode: pb::AssemblyMode::Assigned.into(),
            smoothing: Some(pb::SmoothingOptions {
                min_silent_gap_s: bad,
                ..Default::default()
            }),
            ..Default::default()
        };
        assert!(AssemblyPlan::from_request(Some(&options)).is_err(), "{bad}");
    }
}
