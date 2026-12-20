//! The two-jobs-at-once check the CPU and host native tests share.

use ot_engine_asr::WindowResult;
use ot_engine_asr::testing::FakePcm;
use ot_engine_asr::whisper::native::NativeWhisper;

use crate::native_support::{Res, run, windows};

/// Two jobs (windows one and two per chunk) each run alone, then both at once on `backend`.
/// Returns `[(solo, together); 2]`, one pair per job.
pub(crate) fn solo_and_together(
    backend: &NativeWhisper,
    pcm: &FakePcm,
    chunks: &[std::ops::Range<u64>],
) -> Res<[(Vec<WindowResult>, Vec<WindowResult>); 2]> {
    let (a, b) = (windows(chunks, 1), windows(chunks, 2));
    let solo_a = run(backend, pcm, a.clone())?;
    let solo_b = run(backend, pcm, b.clone())?;
    let together = std::thread::scope(|s| {
        let ja = s.spawn(|| run(backend, pcm, a.clone()).map_err(|e| e.to_string()));
        let jb = s.spawn(|| run(backend, pcm, b.clone()).map_err(|e| e.to_string()));
        (ja.join(), jb.join())
    });
    let (Ok(Ok(ta)), Ok(Ok(tb))) = together else {
        return Err(format!("a concurrent job failed: {together:?}").into());
    };
    Ok([(solo_a, ta), (solo_b, tb)])
}
