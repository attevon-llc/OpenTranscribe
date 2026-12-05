//! The scan reads whole frames below the watermark, block by block, and pads the tail the way
//! faster-whisper does.

#[path = "common/pcm.rs"]
mod pcm;

use ot_engine_vad::testing::ScriptedVad;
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
