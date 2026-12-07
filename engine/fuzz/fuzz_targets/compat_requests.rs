//! The bodies of the v0.7.0 sidecar-compatible routes (`/diarize`, `/embed_window`), including the
//! base64 `samples_b64`, parse or are refused with a message; they never panic.
#![no_main]

use libfuzzer_sys::fuzz_target;
use ot_engine_server::http::compat::parse_body;

fuzz_target!(|data: &[u8]| {
    let _ = parse_body("/diarize", data);
    let _ = parse_body("/embed_window", data);
});
