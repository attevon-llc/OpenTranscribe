//! Word re-timing on the FP32 host reference, over a recording's recognised segments: the CPU leg
//! of the word-alignment measurement (`docs/results/benchmarks/v080/rf-al/README.md`).
//!
//! `--segments` is `{"segments": [{"start", "end", "words": [{"w", "start", "end"}]}]}`; `--wav`
//! is 16 kHz mono s16. Prints one JSON document: the model load time, the alignment wall time,
//! the pass report and the re-timed segments in the input's shape.
//!
//! ```text
//! cargo run --release --locked -p ot-engine-align --example align_bench -- \
//!   --model <models root>/align-en/<revision> --wav ES2004a.wav --segments ES2004a.segments.json
//! ```

use std::path::PathBuf;
use std::time::Instant;

use clap::Parser;
use ot_engine_align::{AlignDevice, AlignProvenance, AlignSegment, AlignWord, load_aligner};
use serde_json::{Value, json};

type Result<T = (), E = Box<dyn std::error::Error>> = std::result::Result<T, E>;

#[derive(Parser)]
struct Args {
    /// The `align-<lang>` model set directory.
    #[arg(long)]
    model: PathBuf,
    /// 16 kHz mono s16 audio of the whole recording.
    #[arg(long)]
    wav: PathBuf,
    /// The recognised segments, as above.
    #[arg(long)]
    segments: PathBuf,
    /// The chunk limit, seconds.
    #[arg(long, default_value_t = 10.0)]
    max_chunk_seconds: f64,
    /// Repository, revision and licence recorded in the export.
    #[arg(long, default_value = "facebook/wav2vec2-base-960h")]
    repository: String,
    #[arg(long, default_value = "22aad52d435eb6dbaf354bdad9b0da84ce7d6156")]
    revision: String,
}

fn read_wav(path: &PathBuf) -> Result<Vec<f32>> {
    let mut reader = hound::WavReader::open(path)?;
    let spec = reader.spec();
    if spec.sample_rate != 16_000 || spec.channels != 1 || spec.bits_per_sample != 16 {
        return Err(format!("{}: expected 16 kHz mono s16, got {spec:?}", path.display()).into());
    }
    Ok(reader
        .samples::<i16>()
        .map(|s| s.map(|v| f32::from(v) / 32768.0))
        .collect::<Result<Vec<f32>, _>>()?)
}

fn number(v: &Value, key: &str) -> Result<f64> {
    v[key]
        .as_f64()
        .ok_or_else(|| format!("`{key}` is not a number").into())
}

fn read_segments(path: &PathBuf) -> Result<Vec<AlignSegment>> {
    let doc: Value = serde_json::from_str(&std::fs::read_to_string(path)?)?;
    let mut out = Vec::new();
    for seg in doc["segments"].as_array().ok_or("no `segments`")? {
        let mut words = Vec::new();
        for w in seg["words"].as_array().ok_or("no `words`")? {
            words.push(AlignWord {
                text: w["w"].as_str().ok_or("`w` is not text")?.to_owned(),
                start_s: number(w, "start")?,
                end_s: number(w, "end")?,
            });
        }
        out.push(AlignSegment {
            start_s: number(seg, "start")?,
            end_s: number(seg, "end")?,
            words,
        });
    }
    Ok(out)
}

fn main() -> Result {
    let args = Args::parse();
    let provenance = AlignProvenance {
        repository: args.repository.clone(),
        revision: args.revision.clone(),
        license: "Apache-2.0".into(),
    };
    let started = Instant::now();
    let aligner = load_aligner(
        &args.model,
        &provenance,
        AlignDevice::Host,
        args.max_chunk_seconds,
    )?;
    let load_s = started.elapsed().as_secs_f64();
    let pcm = read_wav(&args.wav)?;
    let mut segments = read_segments(&args.segments)?;
    let started = Instant::now();
    let report = aligner.align(&pcm, &mut segments)?;
    let align_s = started.elapsed().as_secs_f64();
    let audio_s = pcm.len() as f64 / aligner.sample_rate();
    let retimed: Vec<Value> = segments
        .iter()
        .map(|s| {
            json!({
                "start": s.start_s,
                "end": s.end_s,
                "words": s.words.iter()
                    .map(|w| json!({"w": w.text, "start": w.start_s, "end": w.end_s}))
                    .collect::<Vec<_>>(),
            })
        })
        .collect();
    println!(
        "{}",
        serde_json::to_string(&json!({
            "device": "host-fp32",
            "audio_s": audio_s,
            "load_s": load_s,
            "align_s": align_s,
            "rtf": align_s / audio_s,
            "chunks": report.chunks,
            "aligned": report.aligned,
            "fallbacks": report.fallbacks,
            "segments": retimed,
        }))?
    );
    Ok(())
}
