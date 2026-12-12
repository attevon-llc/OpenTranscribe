//! The native Whisper backend on the CPU backend (`NativeDevice::Cpu`) end to end:
//! the synthetic Whisper of O-synth-T over real audio, as `tests/native_host.rs` runs it on the
//! FP32 host reference. Checked:
//!
//! - the CPU device gives the host reference's text, segment and word boundaries, with times and
//!   probabilities within the CPU path's arithmetic (the CPU Whisper design notes
//!   section 5);
//! - two jobs submitted at once on one CPU model each equal their solo runs, bit for bit;
//! - the backend reports itself as a CPU backend.

#![cfg(feature = "native")]

use std::path::Path;
use std::sync::Arc;
use std::time::Duration;

use ot_engine_asr::whisper::native::{
    Budget, LaneSizes, NativeConfig, NativeDevice, NativeResidence, NativeWhisper,
};
use ot_engine_asr::{AsrBackend, Segment, WindowResult};
use ot_whisper::cpu::Compute;

mod native_support;

use native_support::{Res, audio, batcher, descriptor, model, run, windows};

/// Word times may move by one 20 ms alignment frame where two DTW paths tie within the CPU
/// path's rounding; none did on 2026-12-06.
const TIME_TOLERANCE_S: f64 = 0.02;

fn backend(dir: &Path, device: NativeDevice) -> Res<NativeWhisper> {
    let config = NativeConfig {
        dir: dir.to_path_buf(),
        device,
        sizes: LaneSizes {
            groups: 3,
            width: 2,
            steps_per_check: 8,
            decode_capture: false,
        },
        batcher: batcher(256),
        budget: Budget::default(),
        residence: NativeResidence::Fixed,
    };
    Ok(NativeWhisper::start(
        descriptor()?,
        &config,
        Arc::new(|_| {}),
    )?)
}

fn cpu() -> Res<NativeDevice> {
    Ok(NativeDevice::Cpu {
        compute: Arc::new(Compute::new(2)?),
    })
}

fn segments(results: &[WindowResult]) -> Vec<Segment> {
    results
        .iter()
        .flat_map(|w| w.segments.as_slice().to_vec())
        .collect()
}

#[test]
fn the_cpu_device_transcribes_as_the_host_reference_does() -> Res {
    let dir = model()?;
    let (pcm, chunks) = audio()?;
    let all = windows(&chunks, 1);
    let host = backend(dir.path(), NativeDevice::Host)?;
    let want = segments(&run(&host, &pcm, all.clone())?);
    host.shutdown(Duration::from_secs(30))?;
    let cpu = backend(dir.path(), cpu()?)?;
    assert!(cpu.capabilities().cpu && !cpu.capabilities().cuda);
    let got = segments(&run(&cpu, &pcm, all)?);
    cpu.shutdown(Duration::from_secs(30))?;
    assert!(!want.is_empty(), "the reference transcribed nothing");
    assert_eq!(got.len(), want.len(), "segment count");
    for (g, w) in got.iter().zip(&want) {
        assert_eq!(g.text, w.text);
        assert!(
            (g.start_s - w.start_s).abs() <= TIME_TOLERANCE_S,
            "{g:?} vs {w:?}"
        );
        assert!(
            (g.end_s - w.end_s).abs() <= TIME_TOLERANCE_S,
            "{g:?} vs {w:?}"
        );
        assert_eq!(g.words.len(), w.words.len(), "words of {:?}", w.text);
        for (gw, ww) in g.words.iter().zip(&w.words) {
            assert_eq!(gw.text, ww.text);
            assert!(
                (gw.start_s - ww.start_s).abs() <= TIME_TOLERANCE_S,
                "{gw:?} vs {ww:?}"
            );
            assert!(
                (gw.end_s - ww.end_s).abs() <= TIME_TOLERANCE_S,
                "{gw:?} vs {ww:?}"
            );
            assert!(
                (gw.probability - ww.probability).abs() <= 1e-3,
                "{gw:?} vs {ww:?}"
            );
        }
    }
    Ok(())
}

#[test]
fn concurrent_jobs_on_the_cpu_equal_their_solo_runs() -> Res {
    let dir = model()?;
    let whisper = Arc::new(backend(dir.path(), cpu()?)?);
    let (pcm, chunks) = audio()?;
    let (a, b) = (windows(&chunks, 1), windows(&chunks, 2));
    let solo_a = run(&whisper, &pcm, a.clone())?;
    let solo_b = run(&whisper, &pcm, b.clone())?;
    let together = std::thread::scope(|s| {
        let ja = s.spawn(|| run(&whisper, &pcm, a.clone()).map_err(|e| e.to_string()));
        let jb = s.spawn(|| run(&whisper, &pcm, b.clone()).map_err(|e| e.to_string()));
        (ja.join(), jb.join())
    });
    let (Ok(Ok(ta)), Ok(Ok(tb))) = together else {
        return Err(format!("a concurrent job failed: {together:?}").into());
    };
    assert_eq!(segments(&solo_a), segments(&ta));
    assert_eq!(segments(&solo_b), segments(&tb));
    whisper.shutdown(Duration::from_secs(30))?;
    Ok(())
}
