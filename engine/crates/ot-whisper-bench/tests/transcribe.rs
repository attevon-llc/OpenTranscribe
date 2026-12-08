//! `ot-whisper-bench transcribe` on the synthetic model, on the host device: a window dump in the
//! oracle's format becomes hypotheses whose tokens equal the host reference model's own decode of
//! the same windows (no lane), with word times from the alignment replay on the file's timeline.

use std::path::{Path, PathBuf};
use std::process::{Command, Output};

use ot_whisper::mel::PadMode;
use ot_whisper::reference::mel::log_mel;
use ot_whisper::reference::model::HostModel;
use ot_whisper::reference::search::{Arithmetic, LogitRules, Strategy, WindowSearch};
use ot_whisper::step::{WindowDecoder, WindowInput};
use ot_whisper::weights::ModelWeights;
use serde_json::{Value, json};

type Res<T = ()> = Result<T, Box<dyn std::error::Error>>;

const SYNTH: &str = concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/../ot-whisper/tests/fixtures/synth"
);
const PROMPT: [u32; 4] = [536, 537, 542, 546];
const SAMPLES: usize = 640_000;
const WINDOWS: [&[[usize; 2]]; 2] = [&[[0, 160_000], [200_000, 360_000]], &[[400_000, 640_000]]];
/// Each window's offset on the speech timeline (the speech before it) and its duration, as
/// faster-whisper's `collect_chunks` reports them.
const META: [(f64, f64); 2] = [(0.0, 20.0), (20.0, 15.0)];

fn bench(args: &[&str]) -> Result<Output, std::io::Error> {
    Command::new(env!("CARGO_BIN_EXE_ot-whisper-bench"))
        .args(args)
        .output()
}

fn text(bytes: &[u8]) -> String {
    String::from_utf8_lossy(bytes).into_owned()
}

/// A deterministic waveform: two tones and a little noise from an LCG.
fn pcm() -> Vec<i16> {
    let mut state = 12_345u32;
    (0..SAMPLES)
        .map(|i| {
            state = state.wrapping_mul(1_103_515_245).wrapping_add(12_345);
            let t = i as f32 / 16_000.0;
            let noise = f32::from((state >> 16) as u16 as i16) / 32_768.0;
            let v = 0.3 * (t * 440.0 * std::f32::consts::TAU).sin()
                + 0.2 * (t * 1_250.0 * std::f32::consts::TAU).sin()
                + 0.05 * noise;
            (v * 32_767.0) as i16
        })
        .collect()
}

fn export(dir: &Path) -> Res<PathBuf> {
    let model = dir.join("synth");
    let out = bench(&[
        "export-whisper",
        "--model-dir",
        &format!("{SYNTH}/model"),
        "--out",
        &model.to_string_lossy(),
        "--dtype",
        "f32",
        "--license",
        "NOASSERTION",
        "--repository",
        "synthetic",
        "--revision",
        "fixture",
    ])?;
    assert!(out.status.success(), "{}", text(&out.stderr));
    Ok(model)
}

/// `<dir>/windows/synth_a/{windows.json,audio.s16}` as the oracle writes them.
fn dump(dir: &Path, suppress: &[u32], schema: &str) -> Res<PathBuf> {
    let root = dir.join("windows");
    let rec = root.join("synth_a");
    std::fs::create_dir_all(&rec)?;
    let bytes: Vec<u8> = pcm().iter().flat_map(|s| s.to_le_bytes()).collect();
    std::fs::write(rec.join("audio.s16"), bytes)?;
    let windows: Vec<Value> = WINDOWS
        .iter()
        .zip(META)
        .map(|(r, (offset, duration))| json!({"offset": offset, "duration": duration, "ranges": r}))
        .collect();
    let doc = json!({
        "schema": schema, "recording_id": "synth_a", "audio_sha256": "ab", "sample_rate": 16_000,
        "samples": SAMPLES, "pcm": "audio.s16", "prompt": PROMPT, "suppress_tokens": suppress,
        "suppress_blank": true, "windows": windows,
    });
    std::fs::write(rec.join("windows.json"), doc.to_string())?;
    Ok(root)
}

/// The host reference model's greedy decode of the dump's windows, without the lane.
fn expected_tokens(model_dir: &Path, suppress: &[u32]) -> Res<Vec<Vec<u32>>> {
    let weights = ModelWeights::open(model_dir)?;
    let model = HostModel::new(&weights)?;
    let manifest = weights.manifest();
    let search = WindowSearch {
        rules: LogitRules {
            special: manifest.special_tokens()?,
            suppress: suppress.to_vec(),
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
        max_new_tokens: None,
        max_initial_timestamp_index: 50,
        num_hypotheses: 1,
        detect_language: false,
    };
    let audio = pcm();
    let features = WINDOWS
        .iter()
        .map(|ranges| {
            let clip: Vec<i16> = ranges
                .iter()
                .flat_map(|[a, b]| audio[*a..*b].to_vec())
                .collect();
            let mel = log_mel(&clip, manifest.dims.num_mel_bins, PadMode::FeaturesZero)?;
            Ok(mel.into_iter().map(|v| v as f32).collect::<Vec<f32>>())
        })
        .collect::<Res<Vec<_>>>()?;
    let inputs: Vec<WindowInput<'_>> = features
        .iter()
        .map(|f| WindowInput {
            features: f,
            prompt: &PROMPT,
        })
        .collect();
    let results = (&model).decode(&inputs, &search)?;
    Ok(results
        .into_iter()
        .map(|r| {
            r.hypotheses
                .into_iter()
                .next()
                .map(|h| h.tokens)
                .unwrap_or_default()
        })
        .collect())
}

fn read(path: &Path) -> Res<Value> {
    Ok(serde_json::from_str(&std::fs::read_to_string(path)?)?)
}

#[test]
fn transcribe_writes_hypotheses_with_the_reference_models_tokens() -> Res {
    let dir = tempfile::tempdir()?;
    let model = export(dir.path())?;
    let manifest = read(&model.join("manifest.json"))?;
    let suppress: Vec<u32> = serde_json::from_value(manifest["suppress_tokens"].clone())?;
    let windows = dump(dir.path(), &suppress, "ot-wn-file-windows/v1")?;
    let out = dir.path().join("native");
    let done = bench(&[
        "transcribe",
        "--device",
        "host",
        "--model",
        &model.to_string_lossy(),
        "--windows",
        &windows.to_string_lossy(),
        "--tokenizer",
        &format!("{SYNTH}/model/tokenizer.json"),
        "--beam",
        "1",
        "--groups",
        "2",
        "--out",
        &out.to_string_lossy(),
    ])?;
    assert!(done.status.success(), "{}", text(&done.stderr));
    let system = format!("otw{}-synth-beam1-host-fp32", env!("CARGO_PKG_VERSION"));
    assert_eq!(
        text(&done.stdout).trim(),
        out.join(&system).to_string_lossy()
    );

    let tokens = read(&out.join(format!("tokens.{system}.json")))?;
    let got: Vec<Vec<u32>> = serde_json::from_value(tokens["recordings"]["synth_a"].clone())?;
    let want = expected_tokens(&model, &suppress)?;
    assert_eq!(
        got, want,
        "the lane must decode what the reference model decodes"
    );
    assert!(
        want.iter().flatten().any(|t| *t < 535),
        "the case decodes no text token"
    );

    let hyp = read(&out.join(&system).join("synth_a.json"))?;
    assert_eq!(hyp["schema"], "ot-parity-hyp/v1");
    assert_eq!(hyp["recording_id"], "synth_a");
    assert_eq!(hyp["system"], system.as_str());
    assert_eq!(hyp["duration_s"], 40.0);
    let meta = &hyp["system_meta"];
    assert!(
        meta.get("word_times").is_none(),
        "word times are aligned, not window spans"
    );
    // Each window's matrix, (text + 1) × frames FP16, and its text probabilities, FP32: 1,000
    // and 750 encoder frames for the 20 s and 15 s windows.
    let eot: u32 = serde_json::from_value(manifest["tokens"]["eot"].clone())?;
    let d2h: usize = got
        .iter()
        .zip([1000, 750])
        .map(|(tokens, frames)| {
            let text = tokens.iter().filter(|t| **t < eot).count();
            (text + 1) * frames * 2 + text * 4
        })
        .sum();
    assert_eq!(meta["alignment_d2h_bytes"], d2h);
    let words = hyp["words"].as_array().ok_or("words")?;
    assert!(words.len() >= 2, "{words:?}");
    // Speech ranges on the file's timeline, widened by the 0.5 s the segment rules may move a
    // word's edge.
    let speech = [(0.0, 10.0), (12.5, 22.5), (25.0, 40.0)];
    let inside = |t: f64| speech.iter().any(|(a, b)| t >= a - 0.5 && t <= b + 0.5);
    let mut previous = 0.0;
    let mut starts = Vec::new();
    for word in words {
        let (start, end) = (
            word["start"].as_f64().ok_or("start")?,
            word["end"].as_f64().ok_or("end")?,
        );
        assert!(start <= end && start >= previous, "{word}");
        assert!(inside(start) && inside(end), "{word} outside the speech");
        assert!(
            word["p"].as_f64().is_some_and(|p| (0.0..=1.0).contains(&p)),
            "{word}"
        );
        assert!(!word["w"].as_str().ok_or("w")?.contains(char::is_whitespace));
        previous = start;
        starts.push(start);
    }
    starts.dedup();
    assert!(starts.len() > 2, "words share window starts: {starts:?}");

    let timing = read(&out.join(format!("timing.{system}.json")))?;
    assert_eq!(timing["files"][0]["recording_id"], "synth_a");
    assert_eq!(timing["files"][0]["audio_s"], 40.0);
    assert!(
        !out.join(&system)
            .join(format!("timing.{system}.json"))
            .exists()
    );
    Ok(())
}

#[test]
fn the_cuda_device_refuses_a_forbidden_card_before_any_driver_call() -> Res {
    let dir = tempfile::tempdir()?;
    let model = export(dir.path())?;
    let windows = dump(dir.path(), &[], "ot-wn-file-windows/v1")?;
    let tokenizer = format!("{SYNTH}/model/tokenizer.json");
    let out = dir.path().join("native");
    let args = [
        "transcribe",
        "--model",
        &model.to_string_lossy(),
        "--windows",
        &windows.to_string_lossy(),
        "--tokenizer",
        &tokenizer,
        "--out",
        &out.to_string_lossy(),
    ];
    let done = Command::new(env!("CARGO_BIN_EXE_ot-whisper-bench"))
        .args(args)
        .env("CUDA_VISIBLE_DEVICES", "0")
        .env("CUDA_DEVICE_ORDER", "PCI_BUS_ID")
        .env("OT_FORBIDDEN_GPUS", "0")
        .output()?;
    assert_eq!(done.status.code(), Some(1), "{}", text(&done.stderr));
    assert!(
        text(&done.stderr).contains("refused"),
        "{}",
        text(&done.stderr)
    );
    assert!(!out.exists(), "nothing is written");
    Ok(())
}

#[test]
fn the_device_log_mel_needs_the_cuda_device() -> Res {
    refused_on_the_host(&["--device-mel"], "--device-mel needs --device cuda")
}

#[test]
fn device_pcm_and_a_tune_file_need_the_cuda_device() -> Res {
    refused_on_the_host(&["--device-pcm"], "--device-pcm needs --device cuda")?;
    refused_on_the_host(
        &["--tune-dir", "/nonexistent"],
        "--tune-dir needs --device cuda",
    )
}

/// `transcribe --device host` with `flags` exits 1 with `message` and writes nothing.
fn refused_on_the_host(flags: &[&str], message: &str) -> Res {
    let dir = tempfile::tempdir()?;
    let model = export(dir.path())?;
    let out = dir.path().join("native");
    let mut args = vec!["transcribe", "--device", "host"];
    args.extend_from_slice(flags);
    let model = model.to_string_lossy().into_owned();
    let out_arg = out.to_string_lossy().into_owned();
    args.extend_from_slice(&[
        "--model",
        &model,
        "--windows",
        "/nonexistent",
        "--tokenizer",
        "/nonexistent",
        "--out",
        &out_arg,
    ]);
    let done = bench(&args)?;
    assert_eq!(done.status.code(), Some(1), "{}", text(&done.stderr));
    assert!(
        text(&done.stderr).contains(message),
        "{}",
        text(&done.stderr)
    );
    assert!(!out.exists(), "nothing is written");
    Ok(())
}

#[test]
fn a_dump_of_another_schema_is_refused() -> Res {
    let dir = tempfile::tempdir()?;
    let model = export(dir.path())?;
    let windows = dump(dir.path(), &[], "ot-parity-hyp/v1")?;
    let done = bench(&[
        "transcribe",
        "--device",
        "host",
        "--model",
        &model.to_string_lossy(),
        "--windows",
        &windows.to_string_lossy(),
        "--tokenizer",
        &format!("{SYNTH}/model/tokenizer.json"),
        "--out",
        &dir.path().join("o").to_string_lossy(),
    ])?;
    assert_eq!(done.status.code(), Some(1));
    assert!(
        text(&done.stderr).contains("ot-wn-file-windows/v1"),
        "{}",
        text(&done.stderr)
    );
    Ok(())
}

#[test]
fn bad_arguments_are_refused_before_anything_runs() -> Res {
    let base = [
        "transcribe",
        "--model",
        "m",
        "--windows",
        "w",
        "--tokenizer",
        "t",
        "--out",
        "o",
    ];
    for extra in [["--beam", "0"], ["--beam", "9"], ["--device", "gpu0"]] {
        let args: Vec<&str> = base.iter().chain(extra.iter()).copied().collect();
        let done = bench(&args)?;
        assert_eq!(
            done.status.code(),
            Some(2),
            "{extra:?}: {}",
            text(&done.stderr)
        );
    }
    let help = bench(&["--help"])?;
    assert!(text(&help.stdout).contains("transcribe"));
    Ok(())
}
