//! S4b: window-rule studies.
//!
//! (a) Tile versus native: each window embedded with the v4 tiling rule and at native length
//! (speakrs pads or truncates to its 10 s window), cosine between the two, split by window
//! length. (b) Migrated versus inline: for every speaker of every recording, the vector the
//! migration rule builds from the speaker's stored (diarized) segments against speakrs'
//! `speaker_centroids()` of the same diarization, and the mean pairwise cosine of the windows
//! used (`intra_cosine`). Part (b) fixes the GE gate value and the L1-E window rule.

use std::collections::BTreeMap;
use std::path::Path;

use serde::Serialize;
use speakrs::inference::EmbeddingModel;
use spike_common::gpu::GpuTarget;
use spike_common::manifest::Manifest;
use spike_common::result::RunRecord;
use spike_common::stats::{Summary, cosine, mean_pairwise_cosine};
use spike_common::vram::{DEFAULT_INTERVAL, VramSampler};
use spike_common::{Result, wav};
use spike_diar::cli::MathArg;
use spike_diar::embed;
use spike_diar::engine::{self, EngineConfig};
use spike_diar::migration::{Span, windows_for_speaker};
use spike_diar::tile::{WINDOW_SAMPLES, pool};
use spike_diar::windows::WindowList;

use crate::Args;
use crate::windows_io::{WindowAudio, load};

#[derive(Debug, Serialize)]
struct TileVsNative {
    /// Windows shorter than 10 s (repeat-filled when tiled).
    under_10s: Option<Summary>,
    /// Windows of 10 s or more (evenly spaced tiles; native truncates).
    at_least_10s: Option<Summary>,
    all: Option<Summary>,
}

#[derive(Debug, Serialize)]
struct SpeakerRow {
    recording_id: String,
    label: String,
    windows_used: usize,
    speech_seconds: f64,
    chunk_count: usize,
    /// Migration-rule vector against the inline centroid.
    cosine: Option<f64>,
    /// Mean pairwise cosine of the windows used; `None` below two windows.
    intra_cosine: Option<f64>,
}

#[derive(Debug, Serialize)]
struct MigratedVsInline {
    max_window_s: Option<f64>,
    speakers: usize,
    cosine: Option<Summary>,
    intra_cosine: Option<Summary>,
    rows: Vec<SpeakerRow>,
}

#[derive(Debug, Serialize)]
struct S4bData {
    math: &'static str,
    tile_vs_native: TileVsNative,
    migrated_vs_inline: Option<MigratedVsInline>,
}

pub(crate) fn run(args: &Args, out_dir: &Path) -> Result<()> {
    let target = GpuTarget::from_process_env()?;
    let list = load(&args.windows)?;
    let sampler = VramSampler::start_nvml(target, DEFAULT_INTERVAL)?;
    let bundle = embed::model_bundle(args.models_dir.as_deref(), args.speakrs_mode)?;
    let mut model = embed::embedding_model(&bundle, args.speakrs_mode, args.math)?;

    let tile_vs_native = tile_vs_native(&mut model, &list, args)?;
    let migrated_vs_inline = args
        .corpus_file
        .as_deref()
        .map(|corpus| migrated_vs_inline(&mut model, corpus, args))
        .transpose()?;
    let vram = sampler.finish()?;

    let data = S4bData {
        math: args.math.label(),
        tile_vs_native,
        migrated_vs_inline,
    };
    RunRecord::new("S4b", "spike-embed-drift", data)
        .with_gpu(target, vram)
        .write_json(&out_dir.join("S4b.json"))
}

fn tile_vs_native(
    model: &mut EmbeddingModel,
    list: &WindowList,
    args: &Args,
) -> Result<TileVsNative> {
    let ten_s = WINDOW_SAMPLES as f64 / f64::from(wav::SAMPLE_RATE);
    let mut audio = WindowAudio::default();
    let (mut short, mut long) = (Vec::new(), Vec::new());
    for window in &list.windows {
        let samples = audio.samples(&args.audio_dir, window)?;
        let tiled = embed::embed_tiled(model, samples)?;
        let native = embed::embed_native(model, samples)?;
        let value = cosine(&tiled, &native);
        let bucket = if window.end_s - window.start_s < ten_s {
            &mut short
        } else {
            &mut long
        };
        bucket.extend(value);
    }
    let all: Vec<f64> = short.iter().chain(&long).copied().collect();
    Ok(TileVsNative {
        under_10s: Summary::of(&short),
        at_least_10s: Summary::of(&long),
        all: Summary::of(&all),
    })
}

fn migrated_vs_inline(
    model: &mut EmbeddingModel,
    corpus: &Path,
    args: &Args,
) -> Result<MigratedVsInline> {
    let manifest = Manifest::load(corpus)?;
    let max_window_s = (args.max_window_s > 0.0).then_some(args.max_window_s);
    let config = EngineConfig {
        mode: args.speakrs_mode,
        segmentation_math: MathArg::Fp32,
        embedding_math: args.math,
        models_dir: args.models_dir.clone(),
    };
    let mut pipeline = engine::build_pipeline(&config)?;
    let mut rows = Vec::new();
    for recording in &manifest.files {
        let audio = wav::read_mono_16k(&recording.audio_path(&args.audio_dir))?;
        let result = pipeline
            .run_with_file_id(&audio, &recording.recording_id)
            .map_err(|e| spike_common::SpikeError::engine(&recording.recording_id, e))?;
        let mut by_label: BTreeMap<&str, Vec<Span>> = BTreeMap::new();
        for segment in &result.segments {
            by_label
                .entry(segment.speaker.as_str())
                .or_default()
                .push(Span {
                    start: segment.start,
                    end: segment.end,
                });
        }
        for centroid in result.speaker_centroids() {
            let spans = by_label
                .get(centroid.label.as_str())
                .map_or(&[][..], Vec::as_slice);
            let windows = windows_for_speaker(spans, max_window_s);
            let vectors = windows
                .iter()
                .map(|w| embed::embed_tiled(model, wav::slice_seconds(&audio, w.start, w.end)))
                .collect::<Result<Vec<_>>>()?;
            let migrated = pool(&vectors);
            rows.push(SpeakerRow {
                recording_id: recording.recording_id.clone(),
                label: centroid.label,
                windows_used: vectors.len(),
                speech_seconds: centroid.speech_seconds,
                chunk_count: centroid.chunk_count,
                cosine: migrated.and_then(|m| cosine(&m, &centroid.embedding)),
                intra_cosine: mean_pairwise_cosine(&vectors),
            });
        }
    }
    let cosines: Vec<f64> = rows.iter().filter_map(|r| r.cosine).collect();
    let intra: Vec<f64> = rows.iter().filter_map(|r| r.intra_cosine).collect();
    Ok(MigratedVsInline {
        max_window_s,
        speakers: rows.len(),
        cosine: Summary::of(&cosines),
        intra_cosine: Summary::of(&intra),
        rows,
    })
}
