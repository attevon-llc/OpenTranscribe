//! Any byte string is a well-formed or a refused child frame, never a panic.
#![no_main]

use libfuzzer_sys::fuzz_target;
use ot_engine_audio::protocol::{ChildFrame, ParentFrame};

fuzz_target!(|data: &[u8]| {
    let _ = ChildFrame::decode(data);
    let _ = ParentFrame::decode(data);
});
