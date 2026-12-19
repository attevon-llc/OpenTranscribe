//! The GPU scan (`SileroCuda`, `[vad] device = "cuda"`) on a card: faster-whisper 1.2.1's
//! probabilities on `sample_short.wav` within 1e-4 with the same regions, the CPU port's within
//! 1e-4 on a long recording, a scan split across pushes and device chunks equal to one push, and
//! two scans sharing the device copy without touching each other's state.
//!
//! Runs only with `OT_VAD_REQUIRE_GPU=1` (then fails rather than skips); refuses unless
//! `CUDA_VISIBLE_DEVICES` names allowed cards only, never GPU 0. Needs the weights and the nn
//! kernels:
//!
//! ```text
//! CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 OT_VAD_REQUIRE_GPU=1 \
//!   OT_ENGINE_TEST_MODELS=<dir holding silero_vad_v6.onnx> \
//!   OT_VAD_LONG_WAV=/mnt/nas/datasets/speech/ami/audio/ES2004a.Mix-Headset.wav \
//!   cargo test -p ot-engine-vad --features kernels --test silero_gpu -- --nocapture
//! ```

#![expect(
    clippy::unwrap_used,
    clippy::panic,
    reason = "helpers outside #[test] fns: any failure must fail the test"
)]

#[path = "common/fixture.rs"]
mod fixture;
#[path = "common/pcm.rs"]
mod pcm;

use std::path::{Path, PathBuf};
use std::sync::Arc;

use ot_engine_vad::silero::{CHUNK_ROWS, SILERO_V6_FILE, SileroCuda, SileroV6};
use ot_engine_vad::{RegionParams, VadFrames, VadModel, VadScan, regions};

const FRAME: usize = 512;

/// The app's VAD options (`DEFAULT_VAD_*` of `backend/app/core/constants/transcription.py`).
const APP: RegionParams = RegionParams {
    threshold: 0.5,
    neg_threshold: None,
    min_speech_ms: 250,
    min_silence_ms: 2000,
    speech_pad_ms: 400,
};

fn model_file() -> PathBuf {
    PathBuf::from(std::env::var_os("OT_ENGINE_TEST_MODELS").unwrap()).join(SILERO_V6_FILE)
}

/// The device copy on the one allowed card, or `None` when the leg was not asked for.
fn device() -> Option<Arc<SileroCuda>> {
    if std::env::var("OT_VAD_REQUIRE_GPU").as_deref() != Ok("1") {
        eprintln!("skipped: set OT_VAD_REQUIRE_GPU=1 to run the GPU VAD tests");
        return None;
    }
    let visible = std::env::var("CUDA_VISIBLE_DEVICES").unwrap_or_default();
    let cards: Vec<&str> = visible.split(',').map(str::trim).collect();
    if visible.trim().is_empty()
        || cards
            .iter()
            .any(|card| *card == "0" || card.parse::<u32>().is_err())
    {
        panic!(
            "refused: CUDA_VISIBLE_DEVICES={visible:?} must name allowed cards only, never GPU 0"
        );
    }
    Some(SileroCuda::open(&model_file(), 0).unwrap())
}

fn read_wav(path: &Path) -> Vec<f32> {
    hound::WavReader::open(path)
        .unwrap()
        .samples::<i16>()
        .map(|s| f32::from(s.unwrap()) / 32768.0)
        .collect()
}

fn sample_short() -> Vec<f32> {
    read_wav(
        &Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../../backend/tests/fixtures/media/sample_short.wav"),
    )
}

/// The recording padded as `VadScan` pads it.
fn padded(mut audio: Vec<f32>) -> Vec<f32> {
    let frames = audio.len() / FRAME + 1;
    audio.resize(frames * FRAME, 0.0);
    audio
}

fn worst(a: &[f32], b: &[f32]) -> f32 {
    assert_eq!(a.len(), b.len());
    a.iter()
        .zip(b)
        .map(|(x, y)| (x - y).abs())
        .fold(0.0f32, f32::max)
}

#[test]
fn the_card_meets_faster_whisper_on_sample_short() {
    let Some(device) = device() else { return };
    let fx = fixture::fixture().unwrap();
    let audio = sample_short();
    let pcm = pcm::GrowingPcm::new(audio);
    // Three steps, so the state and context carry across pushes as on a growing spool.
    let mut scan = VadScan::new(device.model(), 100);
    for (upto, complete) in [(40_000, false), (100_000, false), (fx.audio_samples, true)] {
        pcm.grow_to(upto, complete);
        scan.advance(&pcm).unwrap();
    }
    let got = scan.frames().probs();
    let max_diff = worst(got, &fx.probs);
    eprintln!("sample_short: max |p - p_fw| = {max_diff:.3e}");
    assert!(max_diff <= 1e-4, "max |p - p_fw| = {max_diff}");
    let frames = VadFrames::from_parts(got.to_vec(), fx.audio_samples, true);
    for case in &fx.cases {
        let want: Vec<_> = case.regions.iter().map(|r| r[0]..r[1]).collect();
        let params = case.params.region_params();
        assert_eq!(regions(&frames, &params), want, "regions for {params:?}");
    }
}

#[test]
fn the_card_meets_the_cpu_port_on_a_long_recording() {
    let Some(device) = device() else { return };
    let Some(wav) = std::env::var_os("OT_VAD_LONG_WAV") else {
        panic!("set OT_VAD_LONG_WAV to a 16 kHz mono 16-bit WAV (an AMI meeting)");
    };
    let pcm = padded(read_wav(Path::new(&wav)));
    let samples = pcm.len() as u64;
    let want = SileroV6::load(&model_file())
        .unwrap()
        .push(&pcm)
        .unwrap()
        .to_vec();
    let started = std::time::Instant::now();
    let mut model = device.model();
    let got = model.push(&pcm).unwrap().to_vec();
    let wall = started.elapsed();
    let flips = got
        .iter()
        .zip(&want)
        .filter(|(a, b)| (**a > 0.5) != (**b > 0.5))
        .count();
    let max_diff = worst(&got, &want);
    eprintln!(
        "{} frames: max |p - p_cpu| = {max_diff:.3e}, {flips} flips at 0.5, scan {:.1} ms \
         (unmeasured before this run; includes the host STFT)",
        got.len(),
        wall.as_secs_f64() * 1e3
    );
    assert!(max_diff <= 1e-4, "max |p - p_cpu| = {max_diff}");
    let (a, b) = (
        VadFrames::from_parts(got, samples, true),
        VadFrames::from_parts(want, samples, true),
    );
    assert_eq!(regions(&a, &APP), regions(&b, &APP), "app regions differ");
}

#[test]
fn a_scan_split_across_pushes_and_chunks_is_one_push() {
    let Some(device) = device() else { return };
    // Long enough to cross two device chunks: pushes of 1 frame, CHUNK_ROWS - 1, CHUNK_ROWS + 1
    // and the rest, against one push of everything.
    let base = sample_short();
    let frames = 2 * CHUNK_ROWS + 300;
    let pcm: Vec<f32> = base.iter().copied().cycle().take(frames * FRAME).collect();
    let whole = device.model().push(&pcm).unwrap().to_vec();
    let mut split = device.model();
    let mut got = Vec::new();
    let mut at = 0;
    for n in [
        1,
        CHUNK_ROWS - 1,
        CHUNK_ROWS + 1,
        frames - 2 * CHUNK_ROWS - 1,
    ] {
        got.extend_from_slice(split.push(&pcm[at * FRAME..(at + n) * FRAME]).unwrap());
        at += n;
    }
    let differing = got
        .iter()
        .zip(&whole)
        .filter(|(a, b)| a.to_bits() != b.to_bits())
        .count();
    let max_diff = worst(&got, &whole);
    eprintln!("split scan: {differing} of {frames} differ, max {max_diff:.3e}");
    assert!(
        max_diff <= 1e-6,
        "a split changed a probability by {max_diff}"
    );
}

#[test]
fn two_scans_share_the_device_copy_without_sharing_state() {
    let Some(device) = device() else { return };
    let pcm = padded(sample_short());
    let other: Vec<f32> = pcm.iter().map(|x| -x * 0.3).collect();
    let alone = device.model().push(&pcm).unwrap().to_vec();
    let (mut a, mut b) = (device.model(), device.model());
    let mut interleaved = Vec::new();
    for (pa, pb) in pcm.chunks(40 * FRAME).zip(other.chunks(40 * FRAME)) {
        interleaved.extend_from_slice(a.push(pa).unwrap());
        b.push(pb).unwrap();
    }
    // Pushes of 40 frames against one push: equal up to the products' rows (1e-6, as the CPU
    // port's own split test); another scan's state would move them far more.
    let shared = worst(&interleaved, &alone);
    assert!(
        shared <= 1e-6,
        "another scan's pushes moved this one by {shared}"
    );
    a.reset();
    let again = a.push(&pcm).unwrap().to_vec();
    assert_eq!(again, alone, "reset kept state");
}
