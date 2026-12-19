//! The Rust side of the `silero-vad` parity target (`scripts/bench/model_parity/`): scans the three
//! baseline-3 recordings with the engine's VAD and writes the oracle's layout.
//!
//! ```text
//! OT_ENGINE_TEST_MODELS=<dir holding model.safetensors> \
//!   vad_parity run --model silero-vad --inputs <work>/inputs --out <dir>
//! ```
//!
//! `OT_VAD_DEVICE=cuda` scans on the card the process sees as ordinal 0, as `[vad] device =
//! "cuda"` does (`SileroCuda`; build the example with `--features kernels`); unset or `cpu` is
//! the CPU port.
//!
//! `<inputs>/b3/<name>.json` names each recording's WAV (`audio`); `<out>/outputs.json` holds, per
//! recording, one probability per 512-sample frame and the speech regions under the app's
//! defaults (`DEFAULT_VAD_*` of `backend/app/core/constants/transcription.py`), exactly as
//! `oracle_vad.py` writes them for faster-whisper 1.2.1, plus the scan's wall time.

use std::error::Error;
use std::ops::Range;
use std::path::{Path, PathBuf};
use std::time::Instant;

use ot_engine_audio::spool::{PcmError, PcmRead, check_range};
use ot_engine_vad::silero::{SILERO_V6_FILE, SileroCuda, SileroV6};
use ot_engine_vad::{
    DEFAULT_BLOCK_FRAMES, FRAME_SAMPLES, RegionParams, VadFrames, VadModel, VadScan, regions,
};
use serde_json::json;

const RECORDINGS: [&str; 3] = ["karpathy", "ES2004a", "IS1009a"];

/// The app's VAD options: `DEFAULT_VAD_THRESHOLD`, `_MIN_SPEECH_MS`, `_MIN_SILENCE_MS`,
/// `_SPEECH_PAD_MS`.
const PARAMS: RegionParams = RegionParams {
    threshold: 0.5,
    neg_threshold: None,
    min_speech_ms: 250,
    min_silence_ms: 2000,
    speech_pad_ms: 400,
};

/// A finished recording held in memory.
struct Whole(Vec<f32>);

impl PcmRead for Whole {
    fn watermark(&self) -> u64 {
        self.0.len() as u64
    }

    fn is_complete(&self) -> bool {
        true
    }

    fn read_f32(&self, range: Range<u64>, out: &mut [f32]) -> Result<(), PcmError> {
        check_range(&range, out.len(), self.watermark())?;
        let start = usize::try_from(range.start).unwrap_or(usize::MAX);
        out.copy_from_slice(&self.0[start..start + out.len()]);
        Ok(())
    }

    fn read_s16(&self, _range: Range<u64>, _out: &mut [i16]) -> Result<(), PcmError> {
        Err(PcmError::Io(std::io::Error::other("not used by the scan")))
    }
}

fn read_wav(path: &Path) -> Result<Vec<f32>, Box<dyn Error>> {
    let mut reader = hound::WavReader::open(path)?;
    let spec = reader.spec();
    if (spec.sample_rate, spec.channels, spec.bits_per_sample) != (16_000, 1, 16) {
        return Err(format!("{}: need 16 kHz mono 16-bit PCM", path.display()).into());
    }
    Ok(reader
        .samples::<i16>()
        .map(|s| s.map(|x| f32::from(x) / 32768.0))
        .collect::<Result<_, _>>()?)
}

fn flag(args: &[String], name: &str) -> Result<PathBuf, Box<dyn Error>> {
    let at = args
        .iter()
        .position(|a| a == name)
        .ok_or(format!("missing {name}"))?;
    Ok(PathBuf::from(
        args.get(at + 1).ok_or(format!("{name} needs a value"))?,
    ))
}

/// The model `OT_VAD_DEVICE` names.
fn model(models: &Path) -> Result<Box<dyn VadModel>, Box<dyn Error>> {
    let file = models.join(SILERO_V6_FILE);
    match std::env::var("OT_VAD_DEVICE").as_deref() {
        Ok("cuda") => Ok(Box::new(SileroCuda::open(&file, 0)?.model())),
        Ok("cpu") | Err(_) => Ok(Box::new(SileroV6::load(&file)?)),
        Ok(other) => Err(format!("OT_VAD_DEVICE={other}: expected cpu or cuda").into()),
    }
}

fn scan(audio: Vec<f32>, models: &Path) -> Result<serde_json::Value, Box<dyn Error>> {
    let samples = audio.len() as u64;
    let model = model(models)?;
    let mut scan = VadScan::new(model, DEFAULT_BLOCK_FRAMES);
    let started = Instant::now();
    scan.advance(&Whole(audio))?;
    let seconds = started.elapsed().as_secs_f64();
    let probs = scan.frames().probs().to_vec();
    let frames = VadFrames::from_parts(probs.clone(), samples, true);
    let speech: Vec<[u64; 2]> = regions(&frames, &PARAMS)
        .into_iter()
        .map(|r| [r.start, r.end])
        .collect();
    Ok(json!({
        "audio_samples": samples,
        "windows": probs.len(),
        "scan_seconds": seconds,
        "us_per_window": seconds * 1e6 / probs.len().max(1) as f64,
        "probs": probs,
        "regions": speech,
    }))
}

fn main() -> Result<(), Box<dyn Error>> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.first().map(String::as_str) != Some("run") {
        return Err("usage: vad_parity run --model ID --inputs DIR --out DIR".into());
    }
    let inputs = flag(&args, "--inputs")?;
    let out = flag(&args, "--out")?;
    let models = PathBuf::from(
        std::env::var_os("OT_ENGINE_TEST_MODELS").ok_or("OT_ENGINE_TEST_MODELS is not set")?,
    );
    let mut files = serde_json::Map::new();
    for name in RECORDINGS {
        let listing: serde_json::Value = serde_json::from_slice(&std::fs::read(
            inputs.join("b3").join(format!("{name}.json")),
        )?)?;
        let audio = listing["audio"].as_str().ok_or("no audio path")?;
        files.insert(name.to_owned(), scan(read_wav(Path::new(audio))?, &models)?);
        eprintln!("{name}: scanned");
    }
    std::fs::create_dir_all(&out)?;
    let doc = json!({
        "frame_samples": FRAME_SAMPLES,
        "params": {
            "threshold": PARAMS.threshold,
            "min_speech_ms": PARAMS.min_speech_ms,
            "min_silence_ms": PARAMS.min_silence_ms,
            "speech_pad_ms": PARAMS.speech_pad_ms,
        },
        "files": files,
    });
    std::fs::write(out.join("outputs.json"), serde_json::to_vec(&doc)?)?;
    Ok(())
}
