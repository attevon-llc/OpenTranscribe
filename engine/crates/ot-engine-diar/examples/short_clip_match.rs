//! Short-clip match-quality measurement: does a speaker heard only at the end of a short clip get a
//! voiceprint that matches the same speaker's voiceprint from the whole meeting?
//!
//! For each recording of a manifest (licence-cleared AMI test split), every reference speaker
//! gets a reference voiceprint: the engine's `Embed` rule (`embed::fit_to_window`, whole 10 s
//! windows or a repeated clip, so the U16 patch does not change it) over up to
//! `--reference-turns` of the speaker's longest exclusive turns, pooled. Then, for each clip
//! length, clips are cut that END at the end of one of the speaker's exclusive turns, so the
//! speaker is heard in the clip's final span (alone, or after other voices when the clip is
//! longer than the turn). Each clip is diarized by speakrs and the centroid covering most of
//! that final span is scored: its cosine to the speaker's reference voiceprint and whether the
//! nearest reference voiceprint of the meeting is the right speaker.
//!
//! The example uses speakrs directly (not `load`, whose recipe check refuses unpatched speakrs),
//! so the same source measures both sides; `scripts/bench/voiceprint-short-clip-eval.sh` builds it
//! against crates.io speakrs (`before`) and the U16-patched one (`after`).
//!
//! ```text
//! cargo run --release -p ot-engine-diar --features cuda-rtx30 --example short_clip_match -- \
//!     --models-dir <speakrs model dir> --manifest /mnt/nas/datasets/speech/MANIFEST.tsv \
//!     --dataset ami --split test --mode cuda --label after --out after.json
//! ```

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use clap::{Parser, ValueEnum};
use ot_engine_diar::embed::{WindowRule, fit_to_window, pool};
use ot_engine_diar::types::Vector;
use serde_json::{Value, json};
use speakrs::ExecutionMode;
use speakrs::inference::{EmbeddingModel, SegmentationModel};
use speakrs::models::ModelBundle;
use speakrs::pipeline::{
    DiarizationPipeline, PipelineConfig, PldaTransform, RuntimeConfig, post_inference,
    segmentation_step_seconds,
};

type BoxError = Box<dyn std::error::Error>;

const SAMPLE_RATE: f64 = 16_000.0;

/// Cut short clips from labelled meetings and score their voiceprints.
#[derive(Debug, Parser)]
struct Args {
    /// The provisioned speakrs model directory.
    #[arg(long)]
    models_dir: PathBuf,
    /// The dataset manifest (`dataset meeting_id audio_path ... split ... reference_rttm`).
    #[arg(long)]
    manifest: PathBuf,
    /// Manifest `dataset` value.
    #[arg(long, default_value = "ami")]
    dataset: String,
    /// Manifest `split` value.
    #[arg(long, default_value = "test")]
    split: String,
    /// Clip lengths in seconds.
    #[arg(long, value_delimiter = ',', default_value = "3,5,8,12")]
    clip_seconds: Vec<f64>,
    /// Clips per speaker and length, spread over the speaker's qualifying turns.
    #[arg(long, default_value_t = 5)]
    clips_per_speaker: usize,
    /// Shortest exclusive turn a clip may end on, in seconds.
    #[arg(long, default_value_t = 1.5)]
    min_turn_seconds: f64,
    /// Exclusive turns pooled into a reference voiceprint (the longest ones).
    #[arg(long, default_value_t = 10)]
    reference_turns: usize,
    /// Execution mode.
    #[arg(long, value_enum, default_value_t = ModeArg::Cpu)]
    mode: ModeArg,
    /// Only the first N recordings (0 = all); for a quick check of the wiring.
    #[arg(long, default_value_t = 0)]
    limit: usize,
    /// Which build this is (`before`, `after`), recorded in the report.
    #[arg(long)]
    label: String,
    /// Where the JSON report goes.
    #[arg(long)]
    out: PathBuf,
}

#[derive(Debug, Clone, Copy, ValueEnum)]
enum ModeArg {
    Cpu,
    Cuda,
}

/// One labelled turn, in seconds.
#[derive(Debug, Clone, Copy)]
struct Span {
    start: f64,
    end: f64,
}

fn main() -> Result<(), BoxError> {
    let args = Args::parse();
    let mode = match args.mode {
        ModeArg::Cpu => ExecutionMode::Cpu,
        ModeArg::Cuda => ExecutionMode::Cuda,
    };
    let bundle = ModelBundle::from_dir(&args.models_dir)?;
    let runtime = RuntimeConfig::default();
    let step = segmentation_step_seconds(mode);
    let mut seg = SegmentationModel::with_mode_and_config(
        bundle.segmentation_path(),
        step as f32,
        mode,
        &runtime,
    )?;
    let mut emb = EmbeddingModel::with_mode_and_config(bundle.embedding_path(), mode, &runtime)?;
    let plda = PldaTransform::from_dir(bundle.plda_dir())?;
    let config = PipelineConfig::for_mode(mode);
    let root = args.manifest.parent().unwrap_or(Path::new("."));

    let mut rows = Vec::new();
    for (meeting, audio_path, rttm_path) in recordings(&args)? {
        let audio = read_wav(&root.join(&audio_path))?;
        let turns = exclusive_turns(&std::fs::read_to_string(root.join(&rttm_path))?);
        let mut references: BTreeMap<String, Vector> = BTreeMap::new();
        for (speaker, spans) in &turns {
            if let Some(v) = reference(&mut emb, &audio, spans, args.reference_turns)? {
                references.insert(speaker.clone(), v);
            }
        }
        eprintln!("{meeting}: {} reference speakers", references.len());
        let mut pipeline = DiarizationPipeline::new_with_config(
            &mut seg,
            &mut emb,
            &args.models_dir,
            config.clone(),
        )?;
        for (speaker, spans) in &turns {
            let Some(target) = references.get(speaker) else {
                continue;
            };
            for &length in &args.clip_seconds {
                for span in clip_ends(spans, length, args.min_turn_seconds, args.clips_per_speaker)
                {
                    let start = span.end - length;
                    let clip = &audio[secs(start)..secs(span.end).min(audio.len())];
                    let artifacts = pipeline.run_inference_only(clip)?;
                    let result = post_inference(artifacts, &config, &plda)?;
                    let final_span = Span {
                        start: span.start.max(start) - start,
                        end: length,
                    };
                    let centroid = covering_centroid(&result, final_span);
                    let (cosine, top1) = match &centroid {
                        Some(c) => score(c, speaker, target, &references),
                        None => (None, false),
                    };
                    rows.push(json!({
                        "meeting": meeting, "speaker": speaker, "clip_s": length,
                        "clip_start_s": start, "target_s": final_span.end - final_span.start,
                        "speakers_found": result.speaker_centroids().len(),
                        "centroid": centroid.is_some(), "cosine": cosine, "top1": top1,
                    }));
                }
            }
        }
    }
    let report = json!({
        "label": args.label,
        "mode": format!("{:?}", args.mode),
        "summary": summary(&rows, &args.clip_seconds),
        "rows": rows,
    });
    std::fs::write(&args.out, serde_json::to_string_pretty(&report)?)?;
    eprintln!("{}", serde_json::to_string_pretty(&report["summary"])?);
    Ok(())
}

fn secs(t: f64) -> usize {
    (t.max(0.0) * SAMPLE_RATE).round() as usize
}

/// `(meeting, audio path, rttm path)` of each manifest row of the dataset and split.
fn recordings(args: &Args) -> Result<Vec<(String, String, String)>, BoxError> {
    let text = std::fs::read_to_string(&args.manifest)?;
    let mut lines = text.lines();
    let header: Vec<&str> = lines.next().ok_or("empty manifest")?.split('\t').collect();
    let col = |name: &str| {
        header
            .iter()
            .position(|h| *h == name)
            .ok_or_else(|| format!("manifest has no `{name}` column"))
    };
    let (dataset, meeting, audio, split, rttm) = (
        col("dataset")?,
        col("meeting_id")?,
        col("audio_path")?,
        col("split")?,
        col("reference_rttm")?,
    );
    let rows: Vec<_> = lines
        .map(|l| l.split('\t').collect::<Vec<_>>())
        .filter(|f| f.get(dataset) == Some(&args.dataset.as_str()))
        .filter(|f| f.get(split) == Some(&args.split.as_str()))
        .filter_map(|f| {
            Some((
                (*f.get(meeting)?).to_owned(),
                (*f.get(audio)?).to_owned(),
                (*f.get(rttm)?).to_owned(),
            ))
        })
        .collect();
    if rows.is_empty() {
        return Err(format!("no {} {} rows in the manifest", args.dataset, args.split).into());
    }
    let keep = if args.limit == 0 {
        rows.len()
    } else {
        args.limit
    };
    Ok(rows.into_iter().take(keep).collect())
}

fn read_wav(path: &Path) -> Result<Vec<f32>, BoxError> {
    let mut reader = hound::WavReader::open(path)?;
    let spec = reader.spec();
    if spec.sample_rate != 16_000 || spec.channels != 1 || spec.bits_per_sample != 16 {
        return Err(format!("{}: not 16 kHz mono 16-bit", path.display()).into());
    }
    Ok(reader
        .samples::<i16>()
        .map(|s| s.map(|v| f32::from(v) / 32_768.0))
        .collect::<Result<_, _>>()?)
}

/// Each speaker's turns with every other speaker's speech cut out (RTTM `SPEAKER` lines).
fn exclusive_turns(rttm: &str) -> BTreeMap<String, Vec<Span>> {
    let mut all: Vec<(String, Span)> = rttm
        .lines()
        .filter_map(|l| {
            let f: Vec<&str> = l.split_whitespace().collect();
            if f.first() != Some(&"SPEAKER") {
                return None;
            }
            let start: f64 = f.get(3)?.parse().ok()?;
            let duration: f64 = f.get(4)?.parse().ok()?;
            let span = Span {
                start,
                end: start + duration,
            };
            Some(((*f.get(7)?).to_owned(), span))
        })
        .collect();
    all.sort_by(|a, b| a.1.start.total_cmp(&b.1.start));
    let mut out: BTreeMap<String, Vec<Span>> = BTreeMap::new();
    for (speaker, span) in &all {
        let mut pieces = vec![*span];
        for (other, o) in &all {
            if other == speaker {
                continue;
            }
            pieces = pieces
                .into_iter()
                .flat_map(|p| {
                    if o.end <= p.start || o.start >= p.end {
                        return vec![p];
                    }
                    let mut keep = Vec::new();
                    if o.start > p.start {
                        keep.push(Span {
                            start: p.start,
                            end: o.start,
                        });
                    }
                    if o.end < p.end {
                        keep.push(Span {
                            start: o.end,
                            end: p.end,
                        });
                    }
                    keep
                })
                .collect();
        }
        out.entry(speaker.clone()).or_default().extend(pieces);
    }
    out
}

/// The speaker's reference voiceprint: the `Embed` rule over its longest exclusive turns.
fn reference(
    emb: &mut EmbeddingModel,
    audio: &[f32],
    spans: &[Span],
    count: usize,
) -> Result<Option<Vector>, BoxError> {
    let mut longest: Vec<Span> = spans
        .iter()
        .copied()
        .filter(|s| s.end - s.start >= 2.0)
        .collect();
    longest.sort_by(|a, b| (b.end - b.start).total_cmp(&(a.end - a.start)));
    let mut vectors = Vec::new();
    for span in longest.into_iter().take(count) {
        let samples = &audio[secs(span.start)..secs(span.end).min(audio.len())];
        for window in fit_to_window(samples, WindowRule::TileTo10s) {
            let v = emb.embed(&window)?;
            vectors.push(<Vector>::try_from(
                v.as_slice().ok_or("non-contiguous embedding")?,
            )?);
        }
    }
    Ok(pool(&vectors).map(|p| p.vector))
}

/// Up to `count` turns at least `min` long that a clip of `length` can end on, spread evenly.
fn clip_ends(spans: &[Span], length: f64, min: f64, count: usize) -> Vec<Span> {
    let ok: Vec<Span> = spans
        .iter()
        .copied()
        .filter(|s| s.end - s.start >= min && s.end >= length)
        .collect();
    if ok.len() <= count {
        return ok;
    }
    (0..count).map(|i| ok[i * ok.len() / count]).collect()
}

/// The centroid whose exclusive turns cover most of `target` (clip seconds).
fn covering_centroid(
    result: &speakrs::pipeline::DiarizationResult,
    target: Span,
) -> Option<Vec<f32>> {
    let mut cover: BTreeMap<&str, f64> = BTreeMap::new();
    for s in &result.exclusive_segments {
        let overlap = s.end.min(target.end) - s.start.max(target.start);
        if overlap > 0.0 {
            *cover.entry(s.speaker.as_str()).or_default() += overlap;
        }
    }
    let label = cover
        .into_iter()
        .max_by(|a, b| a.1.total_cmp(&b.1))?
        .0
        .to_owned();
    result
        .speaker_centroids()
        .into_iter()
        .find(|c| c.label == label)
        .map(|c| c.embedding)
}

fn cosine(a: &[f32], b: &[f32]) -> f32 {
    let dot = |x: &[f32], y: &[f32]| x.iter().zip(y).map(|(p, q)| p * q).sum::<f32>();
    dot(a, b) / (dot(a, a) * dot(b, b)).sqrt()
}

fn score(
    centroid: &[f32],
    speaker: &str,
    target: &Vector,
    references: &BTreeMap<String, Vector>,
) -> (Option<f32>, bool) {
    let best = references
        .iter()
        .map(|(name, v)| (name.as_str(), cosine(centroid, v)))
        .max_by(|a, b| a.1.total_cmp(&b.1));
    (
        Some(cosine(centroid, target)),
        best.is_some_and(|(name, _)| name == speaker),
    )
}

/// Per clip length: clips, clips with a centroid, mean same-speaker cosine, top-1 accuracy.
fn summary(rows: &[Value], lengths: &[f64]) -> Value {
    let per: Vec<Value> = lengths
        .iter()
        .map(|&length| {
            let of: Vec<&Value> = rows
                .iter()
                .filter(|r| r["clip_s"] == json!(length))
                .collect();
            let cosines: Vec<f64> = of.iter().filter_map(|r| r["cosine"].as_f64()).collect();
            let top1 = of.iter().filter(|r| r["top1"] == json!(true)).count();
            json!({
                "clip_s": length,
                "clips": of.len(),
                "with_centroid": cosines.len(),
                "mean_cosine": (!cosines.is_empty())
                    .then(|| cosines.iter().sum::<f64>() / cosines.len() as f64),
                "top1_accuracy": (!of.is_empty()).then(|| top1 as f64 / of.len() as f64),
            })
        })
        .collect();
    Value::Array(per)
}
