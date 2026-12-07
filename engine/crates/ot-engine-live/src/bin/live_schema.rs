//! Prints the JSON Schema of the live protocol, or with `--check <file>` exits 1 when the file
//! differs from what the Rust types say (the drift hook).
//!
//! Docs: <https://docs.rs/schemars/1.2.3/schemars/macro.schema_for.html>.

use std::process::ExitCode;

use ot_engine_live::protocol::LiveWire;

fn render() -> Result<String, serde_json::Error> {
    let schema = schemars::schema_for!(LiveWire);
    let mut out = serde_json::to_string_pretty(&schema)?;
    out.push('\n');
    Ok(out)
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let rendered = match render() {
        Ok(s) => s,
        Err(e) => {
            eprintln!("live_schema: {e}");
            return ExitCode::from(2);
        }
    };
    match args.as_slice() {
        [] => {
            print!("{rendered}");
            ExitCode::SUCCESS
        }
        [flag, path] if flag == "--check" => match std::fs::read_to_string(path) {
            Ok(committed) if committed == rendered => ExitCode::SUCCESS,
            Ok(_) => {
                eprintln!(
                    "{path} is stale: regenerate with `cargo run -p ot-engine-live --bin live_schema > {path}`"
                );
                ExitCode::FAILURE
            }
            Err(e) => {
                eprintln!("live_schema: {path}: {e}");
                ExitCode::from(2)
            }
        },
        _ => {
            eprintln!("usage: live_schema [--check <file>]");
            ExitCode::from(2)
        }
    }
}
