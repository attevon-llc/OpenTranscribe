//! Host-only tasks of the native Whisper spike
//!
//! `xtask export-whisper --repo openai/whisper-large-v3-turbo --out DIR` exports a snapshot
//! from the offline Hugging Face cache into the engine's layout; `xtask verify DIR` checks an
//! exported directory's manifest and file hashes.

use std::path::PathBuf;

use anyhow::Context;
use clap::{Parser, Subcommand};
use ot_whisper::export::{ExportRequest, export, resolve_snapshot};
use ot_whisper::manifest::{Manifest, Source};

#[derive(Parser)]
#[command(about = "Host-only tasks of the native Whisper spike (S11)")]
struct Cli {
    #[command(subcommand)]
    task: Task,
}

#[derive(Subcommand)]
enum Task {
    /// Export a Hugging Face Whisper snapshot (safetensors) into the engine's layout, offline
    ExportWhisper {
        /// Repository id, e.g. openai/whisper-large-v3-turbo
        #[arg(long)]
        repo: String,
        /// Branch, tag or 40-character commit in the cache
        #[arg(long, default_value = "main")]
        revision: String,
        /// The hub cache directory; defaults to $HF_HOME/hub, then ~/.cache/huggingface/hub
        #[arg(long)]
        hub: Option<PathBuf>,
        /// The weights' licence, recorded in the manifest (e.g. MIT, Apache-2.0)
        #[arg(long)]
        license: Option<String>,
        /// Output directory
        #[arg(long)]
        out: PathBuf,
    },
    /// Check an exported directory's manifest and the SHA-256 of its files
    Verify {
        /// The exported directory
        dir: PathBuf,
    },
}

fn default_hub() -> anyhow::Result<PathBuf> {
    if let Some(h) = std::env::var_os("HF_HOME") {
        return Ok(PathBuf::from(h).join("hub"));
    }
    let home = std::env::var_os("HOME").context("neither --hub, HF_HOME nor HOME is set")?;
    Ok(PathBuf::from(home).join(".cache/huggingface/hub"))
}

fn main() -> anyhow::Result<()> {
    match Cli::parse().task {
        Task::ExportWhisper {
            repo,
            revision,
            hub,
            license,
            out,
        } => {
            let hub = hub.map_or_else(default_hub, Ok)?;
            let (snapshot, rev) = resolve_snapshot(&hub, &repo, &revision)?;
            let m = export(&ExportRequest {
                snapshot: &snapshot,
                out: &out,
                source: Source {
                    repo,
                    revision: rev,
                    license,
                },
            })?;
            println!("{}", serde_json::to_string_pretty(&m)?);
        }
        Task::Verify { dir } => {
            let m = Manifest::load(&dir)?;
            m.verify(&dir)?;
            println!(
                "{}: {} @ {} ok",
                dir.display(),
                m.source.repo,
                m.source.revision
            );
        }
    }
    Ok(())
}
