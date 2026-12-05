//! The `ot-engine` binary. L1-C replaces this entry point with the service wiring and the CLI
//! (`serve`, `healthcheck`); until then it only reports its version.

#![forbid(unsafe_code)]

fn main() {
    println!("ot-engine {}", env!("CARGO_PKG_VERSION"));
}
