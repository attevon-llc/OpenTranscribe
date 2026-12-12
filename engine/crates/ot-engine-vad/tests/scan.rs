//! The scan reads whole frames below the watermark, block by block, and pads the tail the way
//! faster-whisper does.

#[path = "common/pcm.rs"]
mod pcm;

use ot_engine_vad::testing::{RecurrentVad, ScriptedVad};
use ot_engine_vad::{VadError, VadScan};
use pcm::GrowingPcm;

#[test]
fn scan_follows_the_watermark_in_bounded_blocks() -> Result<(), VadError> {
    let pcm = GrowingPcm::new((0..5000).map(|i| i as f32 / 5000.0).collect());
    let script: Vec<f32> = (0..10).map(|i| i as f32 / 10.0).collect();
    let mut scan = VadScan::new(ScriptedVad::new(script), 3);

    pcm.grow_to(511, false);
    assert_eq!(scan.advance(&pcm)?, 0, "no whole frame yet");
    pcm.grow_to(4 * 512 + 7, false);
    assert_eq!(scan.advance(&pcm)?, 4);
    assert_eq!(scan.frames().audio_samples(), 4 * 512);
    assert!(!scan.is_finished());

    pcm.grow_to(5000, true);
    // 5000 = 9 whole frames + 392: five more whole frames, then the padded tail.
    assert_eq!(scan.advance(&pcm)?, 6);
    assert!(scan.is_finished());
    assert_eq!(scan.frames().len(), 10);
    assert_eq!(scan.frames().audio_samples(), 5000);
    assert_eq!(scan.frames().probs()[9], 0.9);
    assert_eq!(scan.advance(&pcm)?, 0);

    let (_, model) = scan.into_parts();
    // Blocks of at most three frames, then the tail frame on its own.
    assert_eq!(model.calls, [3, 1, 3, 2, 1]);
    assert_eq!(model.last_frame.len(), 512);
    assert_eq!(model.last_frame[391], pcm.samples[4999]);
    assert!(model.last_frame[392..].iter().all(|&x| x == 0.0));
    Ok(())
}

/// A planner that follows the scan sees every block: `step` adds one block per call, and the tail
/// only once no whole frame is left, so stepping gives the frames and model calls `advance` does.
#[test]
fn a_step_scans_one_block_and_the_tail_last() -> Result<(), VadError> {
    let pcm = GrowingPcm::new((0..5000).map(|i| i as f32 / 5000.0).collect());
    let script: Vec<f32> = (0..10).map(|i| i as f32 / 10.0).collect();
    let mut scan = VadScan::new(ScriptedVad::new(script), 3);
    pcm.grow_to(5000, true);
    let mut steps = Vec::new();
    loop {
        let n = scan.step(&pcm)?;
        if n == 0 {
            break;
        }
        steps.push((n, scan.is_finished()));
    }
    assert_eq!(
        steps,
        [(3, false), (3, false), (3, false), (1, true)],
        "9 whole frames in blocks of three, then the padded tail"
    );
    assert_eq!(scan.frames().audio_samples(), 5000);
    let (_, model) = scan.into_parts();
    assert_eq!(model.calls, [3, 3, 3, 1]);
    Ok(())
}

#[test]
fn a_whole_number_of_frames_gets_one_extra_zero_frame_like_faster_whisper() -> Result<(), VadError>
{
    let pcm = GrowingPcm::new(vec![0.25; 1024]);
    pcm.grow_to(1024, true);
    let mut scan = VadScan::new(ScriptedVad::new(vec![0.5; 4]), 64);
    assert_eq!(scan.advance(&pcm)?, 3);
    assert_eq!(scan.frames().len(), 3);
    assert_eq!(scan.frames().audio_samples(), 1024);
    let (_, model) = scan.into_parts();
    assert!(model.last_frame.iter().all(|&x| x == 0.0));
    Ok(())
}

/// Steps of a growing spool: uneven, below a frame, and across the block size.
const UNEVEN_STEPS: [u64; 9] = [1, 300, 513, 2_000, 2_049, 9_000, 20_000, 33_333, 40_001];

/// A deterministic noise-like signal (an LCG), so the real model has something to carry state
/// over.
fn noise(len: usize) -> Vec<f32> {
    let mut x: u32 = 0x1234_5678;
    (0..len)
        .map(|_| {
            x = x.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
            ((x >> 8) as f32 / (1u32 << 24) as f32 - 0.5) * 0.5
        })
        .collect()
}

fn bits(scan: &VadScan<impl ot_engine_vad::VadModel>) -> Vec<u32> {
    scan.frames().probs().iter().map(|p| p.to_bits()).collect()
}

/// The frames of one scan of a spool that grows by `steps`, then completes.
fn grown<M: ot_engine_vad::VadModel>(
    model: M,
    samples: &[f32],
    steps: &[u64],
    block_frames: usize,
) -> Result<(Vec<u32>, u64), VadError> {
    let pcm = GrowingPcm::new(samples.to_vec());
    let mut scan = VadScan::new(model, block_frames);
    for &upto in steps {
        pcm.grow_to(upto.min(samples.len() as u64), false);
        scan.advance(&pcm)?;
    }
    pcm.grow_to(samples.len() as u64, true);
    scan.advance(&pcm)?;
    assert!(scan.is_finished());
    Ok((bits(&scan), scan.frames().audio_samples()))
}

/// The property the overlap of decode and VAD relies on: scanning while the spool grows, in
/// uneven steps, gives the bits of scanning the finished spool.
fn assert_growth_does_not_change_the_frames<M: ot_engine_vad::VadModel>(
    mut make: impl FnMut() -> M,
) -> Result<(), VadError> {
    // 40,001 samples = 78 whole frames and a padded tail.
    let samples = noise(40_001);
    let (whole, whole_samples) = grown(make(), &samples, &[], ot_engine_vad::DEFAULT_BLOCK_FRAMES)?;
    for block_frames in [1, 7, ot_engine_vad::DEFAULT_BLOCK_FRAMES] {
        let (steps, steps_samples) = grown(make(), &samples, &UNEVEN_STEPS, block_frames)?;
        assert_eq!(steps_samples, whole_samples);
        assert_eq!(steps, whole, "block of {block_frames} frames");
    }
    Ok(())
}

#[test]
fn a_scan_over_a_growing_spool_gives_the_bits_of_the_finished_scan() -> Result<(), VadError> {
    assert_growth_does_not_change_the_frames(RecurrentVad::default)
}

#[test]
fn the_real_silero_scan_over_a_growing_spool_gives_the_bits_of_the_finished_scan()
-> Result<(), VadError> {
    let Some(dir) = std::env::var_os("OT_ENGINE_TEST_MODELS") else {
        return Ok(());
    };
    let path = std::path::PathBuf::from(dir).join(ot_engine_vad::silero::SILERO_V6_FILE);
    assert_growth_does_not_change_the_frames(|| {
        ot_engine_vad::silero::SileroV6::load(&path).expect("the Silero model loads")
    })
}

/// A model that loses its state between pushes, as a scan feeding blocks to a stateless model
/// would: the property test above must tell it from the finished scan.
#[derive(Default)]
struct Forgetful(RecurrentVad);

impl ot_engine_vad::VadModel for Forgetful {
    fn push(&mut self, pcm: &[f32]) -> Result<&[f32], VadError> {
        self.0.reset();
        self.0.push(pcm)
    }

    fn reset(&mut self) {
        self.0.reset();
    }
}

#[test]
fn the_property_test_tells_a_model_that_depends_on_the_block_size_apart() -> Result<(), VadError> {
    let samples = noise(40_001);
    let (whole, _) = grown(Forgetful::default(), &samples, &[], 2048)?;
    let (steps, _) = grown(Forgetful::default(), &samples, &UNEVEN_STEPS, 2048)?;
    assert_ne!(steps, whole);
    Ok(())
}
