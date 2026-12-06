//! Loads the goldens the Python oracle wrote (`backend/tests/fixtures/engine_assembly/`, made by
//! `scripts/engine_fixtures/gen_assembly_goldens.py`) and compares Rust output against them.
//!
//! Comparison is exact: text, speaker labels and every f64 (times, probabilities, margins) must
//! equal Python's, which is stricter than the 1 ms the plan allows. The one thing that could
//! differ in the last bit is a float32 BLAS sum order in the speaker overlap, and the goldens
//! show whether it ever does.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use ot_engine_assemble::{Granularity, PunktTokenizer, Segment, SmoothingConfig, Turn, Word};
use serde::Deserialize;

/// The directory of the goldens, from the crate's manifest directory.
pub(crate) fn golden_dir() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../backend/tests/fixtures/engine_assembly")
}

/// The repository root.
pub(crate) fn repo_root() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..")
}

#[derive(Deserialize)]
struct RawWord {
    word: String,
    start: f64,
    end: f64,
    probability: f64,
}

#[derive(Deserialize)]
struct RawSegment {
    text: String,
    start: f64,
    end: f64,
    words: Vec<RawWord>,
}

#[derive(Deserialize)]
struct RawTurn {
    start: f64,
    end: f64,
    speaker: String,
}

#[derive(Deserialize)]
struct Source {
    rawinfer: String,
}

/// The case's boundary-smoothing preset, as the generator wrote it.
#[derive(Deserialize)]
struct SmoothingSpec {
    max_island_words: usize,
    max_island_duration: f64,
    min_flank_words: usize,
    min_silent_gap: f64,
    margin_threshold: f64,
}

#[derive(Deserialize)]
struct InFile {
    granularity: String,
    smoothing_on: SmoothingSpec,
    #[serde(default)]
    raw_segments: Vec<RawSegment>,
    #[serde(default)]
    turns: Vec<RawTurn>,
    source: Option<Source>,
}

#[derive(Deserialize)]
struct Frozen {
    raw_segments: Vec<RawSegment>,
    diarize_records: Vec<RawTurn>,
}

/// `[word, start, end, probability, speaker, overlap_margin]`.
type GoldenWord = (String, f64, f64, Option<f64>, Option<String>, Option<f64>);

#[derive(Deserialize)]
struct GoldenSegment {
    text: String,
    start: f64,
    end: f64,
    speaker: Option<String>,
    words: Vec<GoldenWord>,
}

#[derive(Deserialize)]
struct OutFile {
    stages: BTreeMap<String, Vec<GoldenSegment>>,
    sentence_spans: Vec<Option<Vec<(usize, usize)>>>,
}

/// One case: its input and the Python output of every stage.
pub(crate) struct Case {
    pub name: String,
    pub raw: Vec<Segment>,
    pub turns: Vec<Turn>,
    pub granularity: Granularity,
    pub smoothing_on: SmoothingConfig,
    stages: BTreeMap<String, Vec<GoldenSegment>>,
    /// Punkt spans (code-point offsets) of each raw segment's stripped text; `None` if blank.
    pub sentence_spans: Vec<Option<Vec<(usize, usize)>>>,
}

fn read<T: for<'de> Deserialize<'de>>(path: &Path) -> T {
    let text = std::fs::read_to_string(path)
        .unwrap_or_else(|e| panic!("cannot read {}: {e}", path.display()));
    serde_json::from_str(&text).unwrap_or_else(|e| panic!("cannot parse {}: {e}", path.display()))
}

fn word_of(w: RawWord) -> Word {
    Word::new(w.word, w.start, w.end, w.probability)
}

fn turn_of(t: RawTurn) -> Turn {
    Turn {
        start: t.start,
        end: t.end,
        speaker: t.speaker,
    }
}

fn segment_of(s: RawSegment) -> Segment {
    Segment::new(
        s.text,
        s.start,
        s.end,
        s.words.into_iter().map(word_of).collect(),
    )
}

/// Names of every case in the golden directory, sorted.
pub(crate) fn case_names() -> Vec<String> {
    let mut names: Vec<String> = std::fs::read_dir(golden_dir())
        .expect("the golden directory exists")
        .filter_map(|e| {
            e.ok()?
                .file_name()
                .to_str()?
                .strip_suffix(".in.json")
                .map(String::from)
        })
        .collect();
    names.sort();
    assert!(
        !names.is_empty(),
        "no goldens found in {}",
        golden_dir().display()
    );
    names
}

/// Loads one case.
pub(crate) fn load(name: &str) -> Case {
    let input: InFile = read(&golden_dir().join(format!("{name}.in.json")));
    let out: OutFile = read(&golden_dir().join(format!("{name}.out.json")));
    let (raw, turns) = match input.source {
        Some(src) => {
            let frozen: Frozen = read(&repo_root().join(src.rawinfer));
            (frozen.raw_segments, frozen.diarize_records)
        }
        None => (input.raw_segments, input.turns),
    };
    Case {
        name: name.to_owned(),
        raw: raw.into_iter().map(segment_of).collect(),
        turns: turns.into_iter().map(turn_of).collect(),
        granularity: if input.granularity == "segment" {
            Granularity::Segment
        } else {
            Granularity::Word
        },
        smoothing_on: SmoothingConfig {
            enabled: true,
            max_island_words: input.smoothing_on.max_island_words,
            max_island_duration: input.smoothing_on.max_island_duration,
            min_flank_words: input.smoothing_on.min_flank_words,
            min_silent_gap: input.smoothing_on.min_silent_gap,
            margin_threshold: input.smoothing_on.margin_threshold,
        },
        stages: out.stages,
        sentence_spans: out.sentence_spans,
    }
}

impl Case {
    /// The Python output of a stage, as library types; `None` when the case omits the stage.
    pub(crate) fn stage(&self, stage: &str) -> Option<Vec<Segment>> {
        self.stages.get(stage).map(|segments| {
            segments
                .iter()
                .map(|s| Segment {
                    text: s.text.clone(),
                    start: s.start,
                    end: s.end,
                    speaker: s.speaker.clone(),
                    words: s
                        .words
                        .iter()
                        .map(|(text, start, end, probability, speaker, margin)| Word {
                            text: text.clone(),
                            start: *start,
                            end: *end,
                            probability: probability.unwrap_or(f64::NAN),
                            speaker: speaker.clone(),
                            overlap_margin: *margin,
                        })
                        .collect(),
                })
                .collect()
        })
    }
}

fn same_f64(a: f64, b: f64) -> bool {
    a == b || (a.is_nan() && b.is_nan())
}

/// The first difference between `got` and `want`, or `None` when they are equal. Words are
/// compared on text, times, probability and speaker, and on the margin when `margins` is set
/// (the margin is transient: only the assignment stage is expected to carry it).
pub(crate) fn first_difference(got: &[Segment], want: &[Segment], margins: bool) -> Option<String> {
    if got.len() != want.len() {
        return Some(format!(
            "segment count: got {}, want {}",
            got.len(),
            want.len()
        ));
    }
    for (i, (g, w)) in got.iter().zip(want).enumerate() {
        if g.text != w.text {
            return Some(format!(
                "segment {i} text: got {:?}, want {:?}",
                g.text, w.text
            ));
        }
        if !same_f64(g.start, w.start) || !same_f64(g.end, w.end) {
            return Some(format!(
                "segment {i} times: got {}..{}, want {}..{}",
                g.start, g.end, w.start, w.end
            ));
        }
        if g.speaker != w.speaker {
            return Some(format!(
                "segment {i} speaker: got {:?}, want {:?}",
                g.speaker, w.speaker
            ));
        }
        if g.words.len() != w.words.len() {
            return Some(format!(
                "segment {i} word count: got {}, want {}",
                g.words.len(),
                w.words.len()
            ));
        }
        for (k, (gw, ww)) in g.words.iter().zip(&w.words).enumerate() {
            if let Some(d) = word_difference(gw, ww, margins) {
                return Some(format!("segment {i} word {k} ({:?}): {d}", ww.text));
            }
        }
    }
    None
}

fn word_difference(g: &Word, w: &Word, margins: bool) -> Option<String> {
    if g.text != w.text {
        return Some(format!("text: got {:?}, want {:?}", g.text, w.text));
    }
    if !same_f64(g.start, w.start) || !same_f64(g.end, w.end) {
        return Some(format!(
            "times: got {}..{}, want {}..{}",
            g.start, g.end, w.start, w.end
        ));
    }
    if !same_f64(g.probability, w.probability) {
        return Some(format!(
            "probability: got {}, want {}",
            g.probability, w.probability
        ));
    }
    if g.speaker != w.speaker {
        return Some(format!(
            "speaker: got {:?}, want {:?}",
            g.speaker, w.speaker
        ));
    }
    if margins && g.overlap_margin.map(f64::to_bits) != w.overlap_margin.map(f64::to_bits) {
        return Some(format!(
            "margin: got {:?}, want {:?}",
            g.overlap_margin, w.overlap_margin
        ));
    }
    None
}

/// Panics with the case, stage and first difference when `got` differs from the golden.
pub(crate) fn assert_stage(case: &Case, stage: &str, got: &[Segment], margins: bool) {
    let want = case
        .stage(stage)
        .unwrap_or_else(|| panic!("{}: no stage {stage}", case.name));
    if let Some(diff) = first_difference(got, &want, margins) {
        panic!("{} / {stage}: {diff}", case.name);
    }
}

/// The NLTK `punkt_tab` English model: `OT_PUNKT_PARAMS_DIR`, else `tokenizers/punkt_tab/english`
/// under an `NLTK_DATA` entry or `~/nltk_data`, the places NLTK looks. Fails loudly when absent.
pub(crate) fn punkt() -> PunktTokenizer {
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
    PunktTokenizer::from_dir(dir).expect("the Punkt model loads")
}
