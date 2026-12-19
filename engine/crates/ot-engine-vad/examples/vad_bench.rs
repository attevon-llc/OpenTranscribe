//! Times a whole-recording Silero scan on the calling thread and on `ot-cpu` pools, and checks
//! that every pool gives the calling thread's probabilities bit for bit (and so its regions).
//!
//! ```text
//! OT_ENGINE_TEST_MODELS=<dir holding silero_vad_v6.onnx> \
//!   cargo run --release -p ot-engine-vad --example vad_bench -- --threads 0,4,8 <16 kHz mono wav>...
//! ```
//!
//! `0` is the scan on the calling thread alone. Each cell is the median of three scans; timings on
//! a shared host are indicative only. The hash of the calling thread's probabilities compares
//! two builds.

use std::error::Error;
use std::ops::Range;
use std::path::{Path, PathBuf};
use std::time::Instant;

use ot_engine_audio::spool::{PcmError, PcmRead, check_range};
use ot_engine_vad::silero::{SILERO_V6_FILE, SileroV6};
use ot_engine_vad::{DEFAULT_BLOCK_FRAMES, RegionParams, VadFrames, VadScan, regions};

/// The app's VAD options (`DEFAULT_VAD_*` of `backend/app/core/constants/transcription.py`).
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

/// One scan of `audio` on `threads` (0: the calling thread): seconds and probabilities.
fn scan(model: &Path, audio: &Whole, threads: usize) -> Result<(f64, Vec<f32>), Box<dyn Error>> {
    let silero = SileroV6::load(model)?;
    let silero = match threads {
        0 => silero,
        n => silero.on_pool(std::sync::Arc::new(ot_cpu::Compute::new(n)?)),
    };
    let mut scan = VadScan::new(silero, DEFAULT_BLOCK_FRAMES);
    let started = Instant::now();
    scan.advance(audio)?;
    Ok((
        started.elapsed().as_secs_f64(),
        scan.frames().probs().to_vec(),
    ))
}

fn main() -> Result<(), Box<dyn Error>> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let (threads, files) = match args.split_first() {
        Some((flag, rest)) if flag == "--threads" => {
            let (list, files) = rest.split_first().ok_or("--threads needs a list")?;
            let threads: Vec<usize> = list.split(',').map(str::parse).collect::<Result<_, _>>()?;
            (threads, files)
        }
        _ => (vec![0], &args[..]),
    };
    let model = PathBuf::from(
        std::env::var_os("OT_ENGINE_TEST_MODELS").ok_or("OT_ENGINE_TEST_MODELS is not set")?,
    )
    .join(SILERO_V6_FILE);
    println!("file threads | scan s  x real time | differing probs  regions equal");
    for file in files {
        let audio = Whole(read_wav(Path::new(file))?);
        let seconds_audio = audio.0.len() as f64 / 16_000.0;
        let (_, reference) = scan(&model, &audio, 0)?;
        // FNV-1a over the probabilities' bits: equal across builds means the same probabilities.
        let fnv = reference.iter().fold(0xcbf2_9ce4_8422_2325u64, |h, p| {
            p.to_bits()
                .to_le_bytes()
                .iter()
                .fold(h, |h, b| (h ^ u64::from(*b)).wrapping_mul(0x0100_0000_01b3))
        });
        println!("{file}: probabilities fnv1a {fnv:016x}");
        let want = regions(
            &VadFrames::from_parts(reference.clone(), audio.watermark(), true),
            &PARAMS,
        );
        for &t in &threads {
            let mut runs = Vec::new();
            let mut probs = Vec::new();
            for _ in 0..3 {
                let (s, p) = scan(&model, &audio, t)?;
                runs.push(s);
                probs = p;
            }
            runs.sort_by(f64::total_cmp);
            let differing = probs
                .iter()
                .zip(&reference)
                .filter(|(a, b)| a.to_bits() != b.to_bits())
                .count();
            let got = regions(
                &VadFrames::from_parts(probs, audio.watermark(), true),
                &PARAMS,
            );
            let name = Path::new(file)
                .file_name()
                .and_then(|n| n.to_str())
                .unwrap_or(file);
            println!(
                "{name} {t:>2} | {:>7.3} {:>8.0}x | {differing:>6} of {}  {}",
                runs[1],
                seconds_audio / runs[1],
                reference.len(),
                got == want
            );
        }
    }
    Ok(())
}
