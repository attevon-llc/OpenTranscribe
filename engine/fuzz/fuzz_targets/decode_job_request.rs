//! Untrusted bytes decoded as the engine's two inbound messages never panic.
#![no_main]

use libfuzzer_sys::fuzz_target;
use ot_engine_proto::v1::{EmbedRequest, JobRequest};
use prost::Message;

fuzz_target!(|data: &[u8]| {
    let _ = JobRequest::decode(data);
    let _ = EmbedRequest::decode(data);
});
