//! Generates the contract types from `engine/proto` at build time.
//!
//! `protox` parses the proto in pure Rust, so no `protoc` binary is needed; its descriptor set is
//! handed to `tonic_prost_build`, which writes the prost messages and the tonic client and
//! server into `OUT_DIR` (tonic-prost-build 0.14.9 `Builder::compile_fds`, protox 0.10.0
//! `compile`). Nothing generated is committed, so the Rust side cannot drift from the proto.

use std::error::Error;

const PROTO_ROOT: &str = "../../proto";
const PROTO_FILE: &str = "ot_engine/v1/engine.proto";
/// KServe's Open Inference Protocol v2, vendored (package `inference`).
const OIP_FILE: &str = "kserve/grpc_predict_v2.proto";

fn main() -> Result<(), Box<dyn Error>> {
    println!("cargo:rerun-if-changed={PROTO_ROOT}/{PROTO_FILE}");
    println!("cargo:rerun-if-changed={PROTO_ROOT}/{OIP_FILE}");
    let descriptors = protox::compile([PROTO_FILE, OIP_FILE], [PROTO_ROOT])?;
    tonic_prost_build::configure()
        // The server crate builds its own channels and listeners with explicit timeouts and
        // message limits; the generated `connect` helper would bypass both.
        .build_transport(false)
        .emit_rerun_if_changed(false)
        // A JobResult is hundreds of bytes inline; boxing it keeps every other JobEvent small
        // (clippy::large_enum_variant). prost-build's documented `boxed` option.
        .boxed(".ot_engine.v1.JobEvent.kind.result")
        .compile_fds(descriptors)?;
    Ok(())
}
