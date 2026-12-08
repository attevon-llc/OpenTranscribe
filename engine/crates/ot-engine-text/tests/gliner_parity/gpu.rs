//! The GPU half of `gliner_parity.rs`: recorded calls and whole-analyzer rows.

#![expect(
    clippy::panic,
    reason = "test helpers: a missing or altered oracle must fail the test"
)]

use std::collections::BTreeSet;
use std::sync::Arc;
use std::time::{Duration, Instant};

use ot_encoder::device::{CudaSpan, EncoderDevice, Launch};
use ot_encoder::program::Precision;
use ot_encoder::span::{SpanBackend, SpanBatch};
use ot_encoder::weights::TensorSource;
use ot_engine_core::Class;
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_gpu::fake::FakeProbe;
use ot_engine_gpu::{EvictingGovernor, ModelRegistry, RegistrySettings, SystemClock, VramBudget};
use ot_engine_text::backend::{PiiDetector, SpanNer, TextSpan};
use ot_engine_text::native::placement::GLINER_PRECISION;
use ot_engine_text::native::{
    CpuPool, CudaPlacement, EncoderPool, EncoderSpec, Placement, PoolSettings, PresidioPii,
    SpacyNlp, SpanModel,
};
use ot_pii::{GlinerConfig, SpanOptions, SpanPrediction};

use super::*;

/// The plan's bound on a GLiNER score (section 3.1 row 11).
const SCORE_ABS: f64 = 2e-3;

/// The app's threshold (`GlinerConfig::app()`).
const THRESHOLD: f64 = 0.30;

/// `[start, end, label, score, score bits]`.
type CallSpan = (usize, usize, String, f64, String);

/// One chunk of `dump_patterns.py --gliner real`.
#[derive(Deserialize)]
struct Chunk {
    id: String,
    text: String,
    calls: Vec<(String, Vec<CallSpan>)>,
    /// `[entity, start, end, score, recognizer, score bits]`.
    results: Vec<(String, usize, usize, f64, String, String)>,
}

#[derive(Deserialize)]
struct Summary {
    labels: Vec<String>,
    timing: std::collections::BTreeMap<String, Timing>,
}

#[derive(Deserialize)]
struct Timing {
    chunks: usize,
    chars: usize,
    seconds_app_analyze: f64,
}

/// The backbone's precision: the engine's ([`GLINER_PRECISION`]), or `OT_GLINER_PRECISION=fp16`
/// to measure the FP16 backbone against the same bound.
fn precision() -> Precision {
    match std::env::var("OT_GLINER_PRECISION").as_deref() {
        Ok("fp16") => Precision::Fp16,
        Ok("fp32") | Err(_) => GLINER_PRECISION,
        Ok(other) => panic!("OT_GLINER_PRECISION={other}: fp16 or fp32"),
    }
}

/// The sets' directory: `$OT_GLINER_REAL_DIR`, else the main checkout's work directory.
fn real_dir() -> PathBuf {
    if let Some(dir) = std::env::var_os("OT_GLINER_REAL_DIR") {
        return PathBuf::from(dir);
    }
    let out = std::process::Command::new("git")
        .args(["rev-parse", "--path-format=absolute", "--git-common-dir"])
        .current_dir(env!("CARGO_MANIFEST_DIR"))
        .output()
        .unwrap();
    let common = PathBuf::from(String::from_utf8(out.stdout).unwrap().trim());
    common
        .parent()
        .unwrap()
        .join(".claude/work/model-parity/gliner-real")
}

/// Every set the committed manifest names, verified by sha256.
fn sets() -> Vec<(String, Vec<Chunk>)> {
    let dir = real_dir();
    let manifest = std::fs::read_to_string(
        Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/gliner_real.sha256"),
    )
    .unwrap();
    manifest
        .lines()
        .filter_map(|l| l.split_once("  "))
        .map(|(digest, file)| {
            let path = dir.join(file);
            assert_eq!(sha256(&path), digest, "{file} is not the recorded file");
            let chunks = serde_json::from_slice(&std::fs::read(&path).unwrap()).unwrap();
            (file.trim_end_matches(".json").to_owned(), chunks)
        })
        .collect()
}

fn device() -> Arc<EncoderDevice> {
    let visible = std::env::var("CUDA_VISIBLE_DEVICES").unwrap_or_default();
    if visible.trim().is_empty()
        || visible
            .split(',')
            .any(|c| c.trim() == "0" || c.trim().parse::<u32>().is_err())
    {
        panic!("refused: CUDA_VISIBLE_DEVICES={visible:?} must name allowed cards, never GPU 0");
    }
    EncoderDevice::open(0).unwrap()
}

/// GLiNER-PII as the engine serves it: the pinned set registered with an [`EncoderPool`] on the
/// card's [`CudaPlacement`] (governor leases, the shared arena, lazy load, the batching runner;
/// a fake 12 GiB budget, the 3080 Ti's), with the text side around the [`SpanModel`].
fn engine_model() -> Arc<GlinerModel> {
    assert_eq!(sha256(&mirror().join("model.safetensors")), WEIGHTS_SHA256);
    let budget = VramBudget {
        vram_budget_mb: 12_288,
        headroom_mb: 0,
        reserved_external_mb: 0,
        pcm_arena_mb: 0,
    };
    let bytes = 12u64 << 30;
    let governor =
        Arc::new(EvictingGovernor::new(budget, Arc::new(FakeProbe::new(bytes, bytes))).unwrap());
    let registry = ModelRegistry::new(
        Arc::clone(&governor),
        Arc::new(SystemClock),
        RegistrySettings {
            min_residency: Duration::from_secs(120),
            load_wait: Duration::from_secs(120),
            load_order: Vec::new(),
        },
    );
    let placement: Arc<dyn Placement> = Arc::new(CudaPlacement::new(0, governor.clone(), None));
    let settings = PoolSettings {
        max_batch: 16,
        max_queue_delay: Duration::ZERO,
        queue_size: 256,
        backfill_min_share: 0.05,
        idle_evict: None,
    };
    let pool = EncoderPool::new(
        registry,
        governor,
        placement,
        Arc::new(SystemClock),
        (settings, Arc::new(EngineMetrics::default())),
    );
    let spec = EncoderSpec {
        set: "gliner-pii".into(),
        info: info(),
        dir: mirror(),
        license: "Apache-2.0".into(),
        class: Class::Backfill,
    };
    let span: SpanModel = pool.add_span(&spec).unwrap();
    Arc::new(GlinerModel::on(&snapshot(), info(), Box::new(span)).unwrap())
}

/// How the two span lists of one text compare.
#[derive(Default)]
struct Calls {
    texts: usize,
    spans: usize,
    same: usize,
    near_threshold: usize,
    worst: f64,
    /// Identical spans whose score differs by more than 1e-3 and by more than [`SCORE_ABS`].
    over: [usize; 2],
    unexplained: Vec<String>,
}

impl Calls {
    fn add(&mut self, text: &str, want: &[CallSpan], got: &[SpanPrediction]) {
        self.texts += 1;
        self.spans += want.len();
        let key = |s: &CallSpan| (s.0, s.1, s.2.clone());
        let theirs: BTreeSet<_> = want.iter().map(key).collect();
        let ours: BTreeSet<_> = got
            .iter()
            .map(|p| (p.start, p.end, p.label.clone()))
            .collect();
        for w in want {
            if let Some(g) = got
                .iter()
                .find(|p| (p.start, p.end, p.label.as_str()) == (w.0, w.1, w.2.as_str()))
            {
                self.same += 1;
                let d = (g.score - w.3).abs();
                self.worst = self.worst.max(d);
                self.over[0] += usize::from(d > 1e-3);
                self.over[1] += usize::from(d > SCORE_ABS);
            }
        }
        let near = |score: f64| (score - THRESHOLD).abs() <= SCORE_ABS;
        // A span on one side only is explained when its own score is at the threshold, or when
        // it overlaps a span (either side) whose score is: it may have won or lost the overlap
        // against that one.
        let at_threshold: Vec<(usize, usize)> = want
            .iter()
            .filter(|w| near(w.3))
            .map(|w| (w.0, w.1))
            .chain(
                got.iter()
                    .filter(|p| near(p.score))
                    .map(|p| (p.start, p.end)),
            )
            .collect();
        for missing in theirs.symmetric_difference(&ours) {
            let score = want
                .iter()
                .find(|w| key(w) == *missing)
                .map(|w| w.3)
                .or_else(|| {
                    got.iter()
                        .find(|p| (p.start, p.end, &p.label) == (missing.0, missing.1, &missing.2))
                        .map(|p| p.score)
                });
            let overlaps = at_threshold
                .iter()
                .any(|&(a, b)| a < missing.1 && missing.0 < b);
            if score.is_some_and(near) || overlaps {
                self.near_threshold += 1;
            } else {
                self.unexplained.push(format!(
                    "{missing:?} ({}) in {:?}",
                    if theirs.contains(missing) {
                        "python only"
                    } else {
                        "rust only"
                    },
                    text.chars().take(80).collect::<String>()
                ));
            }
        }
    }
}

#[test]
#[ignore = "needs GPU 1, the nn kernels, the GLiNER-PII snapshot and the oracle outside git"]
fn gliner_calls_and_the_analyzer_match_python_on_the_gpu() {
    let summary: Summary =
        serde_json::from_slice(&std::fs::read(real_dir().join("summary.json")).unwrap()).unwrap();
    let precision = precision();
    eprintln!("GLiNER backbone: {precision:?}");
    let model = if precision == GLINER_PRECISION {
        engine_model()
    } else {
        let exported = weights(WeightDtype::F16);
        let span =
            CudaSpan::with_precision(device(), &exported, Launch::Graphs, precision).unwrap();
        Arc::new(GlinerModel::new(&snapshot(), info(), Box::new(span)).unwrap())
    };
    let options = GlinerConfig::app().options;
    let package = std::env::var_os("OT_SPACY_PACKAGE").map_or_else(
        || {
            PathBuf::from(concat!(
                env!("CARGO_MANIFEST_DIR"),
                "/../../../backend/venv/lib/python3.12/site-packages/",
                "en_core_web_sm/en_core_web_sm-3.8.0"
            ))
        },
        PathBuf::from,
    );
    let spacy = ModelInfo {
        id: "en_core_web_sm".into(),
        revision: "3.8.0".into(),
    };
    let threads = std::thread::available_parallelism().map_or(4, |n| n.get().min(8));
    let pii = PresidioPii(Arc::new(
        SpacyNlp::load(&package, spacy, Arc::new(CpuPool::new(threads))).unwrap(),
    ));
    let ner: Arc<dyn SpanNer> = model.clone();
    let mut failures = Vec::new();
    for (name, chunks) in sets() {
        calls(
            &name,
            &chunks,
            &model,
            (&summary.labels, &options),
            &mut failures,
        );
        analyzer(&name, &chunks, (&pii, &ner), &summary, &mut failures);
    }
    assert!(failures.is_empty(), "{}", failures.join("\n"));
}

/// Every recorded call of a set, in batches of 64 texts.
fn calls(
    name: &str,
    chunks: &[Chunk],
    model: &GlinerModel,
    (labels, options): (&[String], &SpanOptions),
    failures: &mut Vec<String>,
) {
    let all: Vec<&(String, Vec<CallSpan>)> = chunks.iter().flat_map(|c| &c.calls).collect();
    let mut t = Calls::default();
    let mut dump = String::new();
    let started = Instant::now();
    for batch in all.chunks(64) {
        let texts: Vec<&str> = batch.iter().map(|(text, _)| text.as_str()).collect();
        let got = model
            .predict_batch(Class::Backfill, &texts, labels, options)
            .unwrap();
        for ((text, want), got) in batch.iter().zip(&got) {
            t.add(text, want, got);
            for p in got {
                let bits = p.score.to_bits();
                dump.push_str(&format!(
                    "{}\t{}\t{}\t{bits:016x}\n",
                    p.start, p.end, p.label
                ));
            }
            dump.push('\n');
        }
    }
    let took = started.elapsed();
    // A/B of a device change: every span and its score bits, one blank line per text.
    if let Some(dir) = std::env::var_os("OT_GLINER_DUMP_DIR") {
        std::fs::write(PathBuf::from(dir).join(format!("{name}.tsv")), dump).unwrap();
    }
    let chars: usize = all.iter().map(|(text, _)| text.chars().count()).sum();
    eprintln!(
        "{name} calls: {} texts ({chars} chars), {} python spans, {} identical, {} differ at the \
         threshold, {} unexplained, max score |Δ| {:.3e} ({} over 1e-3, {} over {SCORE_ABS:e}); \
         {:.2} s on the GPU ({:.0} chars/s)",
        t.texts,
        t.spans,
        t.same,
        t.near_threshold,
        t.unexplained.len(),
        t.worst,
        t.over[0],
        t.over[1],
        took.as_secs_f64(),
        chars as f64 / took.as_secs_f64().max(1e-9),
    );
    if t.worst > SCORE_ABS {
        failures.push(format!("{name}: a score differs by {:.3e}", t.worst));
    }
    failures.extend(
        t.unexplained
            .into_iter()
            .take(10)
            .map(|u| format!("{name}: {u}")),
    );
}

/// Presidio's row order: `(-score, start, -(end - start))` after `remove_duplicates`; two rows
/// trade places only when their scores are near enough for the GPU's error to swap them.
fn order_explained(ours: &[Row], theirs: &[Row]) -> bool {
    let mut a = ours.to_vec();
    let mut b = theirs.to_vec();
    let key = |r: &Row| (r.0.clone(), r.1, r.2, r.4.clone());
    a.sort_by_key(key);
    b.sort_by_key(key);
    if a.iter().map(key).ne(b.iter().map(key)) {
        return false;
    }
    let python = |r: &Row| {
        theirs
            .iter()
            .find(|w| key(w) == key(r))
            .map_or(f64::NAN, |w| w.3)
    };
    ours.windows(2)
        .all(|w| python(&w[1]) <= python(&w[0]) + 2.0 * SCORE_ABS)
}

/// Why rows on one side only are not a failure.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Explained {
    /// A GLiNER row whose score (either side's, or the oracle's call) is within [`SCORE_ABS`]
    /// of the threshold.
    Threshold,
    /// A GLiNER row nested in, or holding, a row of the same entity both sides have, with a
    /// score within `2 · SCORE_ABS` of it: Presidio's `remove_duplicates` keeps the higher of
    /// the two, so near-equal scores may keep either.
    Tie,
}

/// The rows both sides have, and why the others (if any) differ; `None` for the reason when
/// no row is one-sided, or when one is and nothing explains it (then the rows are returned
/// unchanged and the caller compares them as they are).
fn one_sided(
    ours: &[Row],
    theirs: &[Row],
    chunk: &Chunk,
) -> (Vec<Row>, Vec<Row>, Option<Explained>) {
    let key = |r: &Row| (r.0.clone(), r.1, r.2, r.4.clone());
    let only = |a: &[Row], b: &[Row]| -> Vec<Row> {
        a.iter()
            .filter(|r| !b.iter().any(|o| key(o) == key(r)))
            .cloned()
            .collect()
    };
    let (mine, python) = (only(ours, theirs), only(theirs, ours));
    if mine.is_empty() && python.is_empty() {
        return (ours.to_vec(), theirs.to_vec(), None);
    }
    let call_scores = |r: &Row| -> Vec<f64> {
        chunk
            .calls
            .iter()
            .flat_map(|(_, s)| s)
            .filter(|s| (s.0, s.1) == (r.1, r.2))
            .map(|s| s.3)
            .collect()
    };
    let near = |x: f64| (x - THRESHOLD).abs() <= SCORE_ABS;
    let mut why = Explained::Tie;
    for (r, side) in mine
        .iter()
        .map(|r| (r, ours))
        .chain(python.iter().map(|r| (r, theirs)))
    {
        if r.4 != "GLiNERRecognizer" {
            return (ours.to_vec(), theirs.to_vec(), None);
        }
        if near(r.3) || call_scores(r).into_iter().any(near) {
            why = Explained::Threshold;
            continue;
        }
        let tie = side.iter().any(|c| {
            c.0 == r.0
                && key(c) != key(r)
                && ((c.1 <= r.1 && r.2 <= c.2) || (r.1 <= c.1 && c.2 <= r.2))
                && (c.3 - r.3).abs() <= 2.0 * SCORE_ABS
        }) || call_scores(r).into_iter().any(|x| {
            side.iter().any(|c| {
                c.0 == r.0
                    && ((c.1 <= r.1 && r.2 <= c.2) || (r.1 <= c.1 && c.2 <= r.2))
                    && (c.3 - x).abs() <= 2.0 * SCORE_ABS
            })
        });
        if !tie {
            return (ours.to_vec(), theirs.to_vec(), None);
        }
    }
    let both = |a: &[Row], b: &[Row]| -> Vec<Row> {
        a.iter()
            .filter(|r| b.iter().any(|o| key(o) == key(r)))
            .cloned()
            .collect()
    };
    (both(ours, theirs), both(theirs, ours), Some(why))
}

/// `[entity, start, end, score, recognizer]`.
type Row = (String, usize, usize, f64, String);

/// Every chunk through `Text.DetectPii`'s backend, 16 chunks a call.
fn analyzer(
    name: &str,
    chunks: &[Chunk],
    (pii, ner): (&PresidioPii, &Arc<dyn SpanNer>),
    summary: &Summary,
    failures: &mut Vec<String>,
) {
    let (mut rows, mut same, mut reordered, mut near, mut ties) = (0, 0, 0, 0, 0);
    let mut worst = 0.0f64;
    let mut elapsed = Duration::ZERO;
    for batch in chunks.chunks(16) {
        let texts: Vec<String> = batch.iter().map(|c| c.text.clone()).collect();
        let started = Instant::now();
        let got = pii
            .detect(Class::Backfill, &texts, "en", Some(ner))
            .unwrap();
        elapsed += started.elapsed();
        for (chunk, got) in batch.iter().zip(got) {
            rows += chunk.results.len();
            let ours: Vec<Row> = got.iter().map(row).collect();
            let theirs: Vec<Row> = chunk
                .results
                .iter()
                .map(|r| (r.0.clone(), r.1, r.2, r.3, r.4.clone()))
                .collect();
            let key = |r: &Row| (r.0.clone(), r.1, r.2, r.4.clone());
            let (ours_kept, theirs_kept, why) = one_sided(&ours, &theirs, chunk);
            let in_order = ours.iter().map(key).eq(theirs.iter().map(key));
            match why {
                Some(Explained::Threshold) => near += 1,
                Some(Explained::Tie) => ties += 1,
                None => {}
            }
            if in_order || (why.is_some() && order_explained(&ours_kept, &theirs_kept)) {
                same += theirs_kept.len();
                reordered += usize::from(!in_order && why.is_none());
            } else if why.is_none() && order_explained(&ours, &theirs) {
                same += theirs.len();
                reordered += 1;
            } else {
                failures.push(format!(
                    "{}: rows differ\n  want {theirs:?}\n  got  {ours:?}",
                    chunk.id
                ));
                continue;
            }
            for w in &theirs_kept {
                let Some(g) = ours_kept.iter().find(|g| key(g) == key(w)) else {
                    continue;
                };
                let d = (g.3 - w.3).abs();
                worst = worst.max(d);
                if w.4 != "GLiNERRecognizer" && d != 0.0 {
                    failures.push(format!("{}: {} score {} vs {}", chunk.id, w.0, g.3, w.3));
                }
            }
        }
    }
    let python = summary.timing.get(name);
    eprintln!(
        "{name} analyzer: {} chunks, {rows} rows, {same} identical ({reordered} chunks reordered \
         by near-equal scores), {near} chunks differ at the threshold, {ties} by a near-equal \
         duplicate, max score |Δ| \
         {worst:.3e}; DetectPii backend (ot-spacy, analyzer, GPU GLiNER) {:.2} s, Python \
         (spaCy, Presidio, GLiNER CPU) {:.2} s for {} chunks of {} chars",
        chunks.len(),
        elapsed.as_secs_f64(),
        python.map_or(f64::NAN, |t| t.seconds_app_analyze),
        python.map_or(0, |t| t.chunks),
        python.map_or(0, |t| t.chars),
    );
    if worst > SCORE_ABS {
        failures.push(format!("{name}: an analyzer score differs by {worst:.3e}"));
    }
}

fn row(s: &TextSpan) -> Row {
    (
        s.entity.clone(),
        s.start as usize,
        s.end as usize,
        s.score,
        s.recognizer.clone(),
    )
}

/// A Presidio chunk with no whitespace (a URL-like path of 60 mixed-case segments, each one
/// word of ten subtokens) passes 512 tokens with the app's prompt. gliner runs it at its full
/// length; so must the engine (the 1024 bucket), and its probabilities must track the FP32
/// host reference (itself within 7.7e-7 of gliner) as the short rows do.
#[test]
#[ignore = "needs GPU 1, the nn kernels, the GLiNER-PII snapshot and the oracle outside git"]
fn a_whitespace_free_chunk_past_512_tokens_runs_as_gliner_runs_it() {
    let summary: Summary =
        serde_json::from_slice(&std::fs::read(real_dir().join("summary.json")).unwrap()).unwrap();
    let text = "x9Qz7Kp2Wv/".repeat(60);
    let exported = weights(WeightDtype::F32);
    let host = ot_encoder::reference::gliner::HostSpan::new(&exported).unwrap();
    let text_side = GlinerModel::new(&snapshot(), info(), Box::new(host)).unwrap();
    let encoded = text_side.encode(&text, &summary.labels).unwrap().unwrap();
    let tokens = encoded.ids.len();
    eprintln!("{} words, {tokens} tokens", encoded.words.len());
    assert!(tokens > 512 && tokens <= 1024, "{tokens} tokens");
    let pad = exported.manifest().dims.pad_token_id;
    let batch = SpanBatch::new(vec![(encoded.ids, encoded.starts)], pad).unwrap();
    let want = ot_encoder::reference::gliner::HostSpan::new(&exported)
        .unwrap()
        .scores(&batch)
        .unwrap();
    let span =
        CudaSpan::with_precision(device(), &exported, Launch::Graphs, GLINER_PRECISION).unwrap();
    let got = span.scores(&batch).unwrap();
    let worst = got[0]
        .probs
        .iter()
        .zip(&want[0].probs)
        .map(|(a, b)| (a - b).abs())
        .fold(0.0f32, f32::max);
    eprintln!("max |dp| against the FP32 host reference: {worst:.3e}");
    assert!(f64::from(worst) <= SCORE_ABS / 5.0, "max |dp| {worst:e}");
    // And through the engine's model, as DetectPii calls it.
    let spans = engine_model()
        .predict_batch(
            Class::Backfill,
            &[&text],
            &summary.labels,
            &GlinerConfig::app().options,
        )
        .unwrap();
    eprintln!("engine: {} spans", spans[0].len());
}
