//! Any byte string is a canonical WAV, another format or a refusal, and streaming it never panics.
#![no_main]

use std::io::Cursor;

use libfuzzer_sys::fuzz_target;
use ot_engine_audio::wav::WavHandoff;

fuzz_target!(|data: &[u8]| {
    if let Ok(Some(handoff)) = WavHandoff::open(Cursor::new(data.to_vec())) {
        let _ = handoff.len_samples();
    }
});
