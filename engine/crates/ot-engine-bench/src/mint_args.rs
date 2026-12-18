//! The command-line flags that say where a simulated session gets its URL and token, shared by
//! `ot-live-sim run` and `ot-engine-bench load run`.

use std::path::PathBuf;

use clap::{Args, ValueEnum};

use crate::mint;
use crate::sim::{Minter, Source};

/// How tokens are made.
#[derive(Debug, Clone, Copy, ValueEnum)]
pub enum MintMode {
    /// A token signed with `--key` (an engine started with the matching public key).
    Local,
    /// A session opened through the application's API (`--api-url`, `--cookie-file`).
    Api,
}

/// Where sessions connect and how they authenticate.
#[derive(Debug, Clone, Args)]
pub struct MintArgs {
    /// `ws://host:port/v1/live` of the engine (for `--mint local`; `api` takes it from the API).
    #[arg(long)]
    pub ws_url: Option<String>,
    /// How tokens are made.
    #[arg(long, value_enum, default_value = "local")]
    pub mint: MintMode,
    /// The engine's `live.engine_name`, the `eng` claim of a local token (`--mint local`);
    /// default: that of the engine configuration a cell starts, else `ot-engine`.
    #[arg(long)]
    pub engine_name: Option<String>,
    /// Ed25519 PKCS#8 PEM private key for `--mint local`.
    #[arg(long)]
    pub key: Option<PathBuf>,
    /// Application URL for `--mint api`.
    #[arg(long)]
    pub api_url: Option<String>,
    /// A file holding the `Cookie` header value of a logged-in test user, for `--mint api` (a
    /// file, not an argument: an argument shows in `ps`).
    #[arg(long)]
    pub cookie_file: Option<PathBuf>,
    /// Language requested.
    #[arg(long, default_value = "en")]
    pub language: String,
    /// The `Origin` header of the WebSocket handshake; default: `http(s)://` and the authority of
    /// the socket URL, which the engine takes as same-origin. Set it to an origin in the engine's
    /// `live.allowed_origins` when the socket is reached under another host name.
    #[arg(long)]
    pub origin: Option<String>,
}

impl MintArgs {
    /// Points a local-token run with no `--ws-url` at `http` (`host:port`), the engine's own
    /// listener.
    pub(crate) fn default_ws_url(&mut self, http: &str) {
        if matches!(self.mint, MintMode::Local) && self.ws_url.is_none() {
            self.ws_url = Some(format!("ws://{http}/v1/live"));
        }
    }

    /// Names the engine instance of a local-token run with no `--engine-name`.
    pub(crate) fn default_engine_name(&mut self, name: &str) {
        if self.engine_name.is_none() {
            self.engine_name = Some(name.to_owned());
        }
    }

    /// The minter the flags describe.
    ///
    /// # Errors
    ///
    /// A message naming the flag that is missing or the file that cannot be read.
    pub fn minter(&self) -> Result<Minter, String> {
        let source = match self.mint {
            MintMode::Local => {
                let path = self.key.as_ref().ok_or("--mint local needs --key")?;
                let pem = std::fs::read_to_string(path)
                    .map_err(|e| format!("{}: {e}", path.display()))?;
                Source::Local {
                    key: Box::new(mint::signing_key_from_pem(&pem).map_err(|e| e.to_string())?),
                    ws_url: self
                        .ws_url
                        .clone()
                        .ok_or("--ws-url is required with --mint local")?,
                    engine_name: self
                        .engine_name
                        .clone()
                        .unwrap_or_else(|| mint::DEFAULT_ENGINE_NAME.to_owned()),
                }
            }
            MintMode::Api => {
                let path = self
                    .cookie_file
                    .as_ref()
                    .ok_or("--mint api needs --cookie-file")?;
                let cookie = std::fs::read_to_string(path)
                    .map_err(|e| format!("--cookie-file {}: {e}", path.display()))?;
                Source::Api {
                    api_url: self.api_url.clone().ok_or("--mint api needs --api-url")?,
                    cookie: cookie.trim().to_owned(),
                }
            }
        };
        Ok(Minter {
            source,
            language: self.language.clone(),
            origin: self.origin.clone(),
        })
    }
}
