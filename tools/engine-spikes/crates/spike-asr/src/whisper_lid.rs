//! Whisper `detect_language` as an S9 LID candidate: one or several probe windows per clip.

use anyhow::Result;
use spike_asr_common::lid::probe_starts;
use spike_asr_common::mel::{FRAMES_PER_WINDOW, LogMel};

use crate::whisper_ct2::Ct2Whisper;

/// Top-5 languages averaged over `probes` windows spread across the clip.
///
/// # Errors
/// CTranslate2 failure.
pub fn identify(model: &Ct2Whisper, mel: &LogMel, probes: usize) -> Result<Vec<(String, f32)>> {
    let starts = probe_starts(mel.frames, FRAMES_PER_WINDOW, probes);
    let mut totals: Vec<(String, f32)> = Vec::new();
    for start in &starts {
        let mut window = mel.window(*start);
        for (code, p) in model.detect_language(&mut window)? {
            match totals.iter_mut().find(|(c, _)| *c == code) {
                Some(slot) => slot.1 += p,
                None => totals.push((code, p)),
            }
        }
    }
    let n = starts.len() as f32;
    for slot in &mut totals {
        slot.1 /= n;
    }
    totals.sort_by(|a, b| b.1.total_cmp(&a.1));
    totals.truncate(5);
    Ok(totals)
}
