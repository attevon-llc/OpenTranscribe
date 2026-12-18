//! `ot-engine selftest`: checks that need the container (or a GPU) and so cannot run in a lane.
//!
//! A case is a name and a function. Cases are added to [`CASES`] (models load and
//! answer; NVML sees the card; the decoder child starts). The GPU test run runs
//! `ot-engine selftest` inside the image.

use std::io::Write;

use ot_engine_config::Loaded;

use crate::secret::Secret;
use crate::settings::Settings;

/// What a case may read.
pub struct SelftestCtx<'a> {
    /// The loaded configuration.
    pub loaded: &'a Loaded,
    /// The server settings read from it.
    pub settings: &'a Settings,
}

impl std::fmt::Debug for SelftestCtx<'_> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("SelftestCtx").finish_non_exhaustive()
    }
}

/// One self-test.
pub(crate) struct Case {
    /// Stable name (`ot-engine selftest <name>` runs only this one).
    pub name: &'static str,
    /// What it checks, for `--list`.
    pub about: &'static str,
    /// The check.
    pub run: fn(&SelftestCtx<'_>) -> Result<(), String>,
}

impl std::fmt::Debug for Case {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Case")
            .field("name", &self.name)
            .field("about", &self.about)
            .finish_non_exhaustive()
    }
}

fn config_resolved(ctx: &SelftestCtx<'_>) -> Result<(), String> {
    ctx.loaded.require_resolved().map_err(|e| e.to_string())
}

fn secret_file(ctx: &SelftestCtx<'_>) -> Result<(), String> {
    let path = &ctx.settings.secret_file;
    let bytes = std::fs::read(path).map_err(|e| format!("cannot read {}: {e}", path.display()))?;
    Secret::from_bytes(&bytes)
        .map(|_| ())
        .ok_or_else(|| format!("{} is empty", path.display()))
}

fn metrics_render(_ctx: &SelftestCtx<'_>) -> Result<(), String> {
    ot_engine_core::metrics::EngineMetrics::default()
        .render()
        .map(|_| ())
        .map_err(|e| e.to_string())
}

/// Every self-test, in run order.
pub(crate) const CASES: &[Case] = &[
    Case {
        name: "config-resolved",
        about: "the effective configuration has no value pending an M0 row",
        run: config_resolved,
    },
    Case {
        name: "secret-file",
        about: "auth.internal_secret_file is readable and not empty",
        run: secret_file,
    },
    Case {
        name: "metrics-render",
        about: "the metrics registry renders",
        run: metrics_render,
    },
];

/// Runs the cases (all, or the one named), printing one line each. True when all passed.
pub fn run(ctx: &SelftestCtx<'_>, only: Option<&str>, out: &mut dyn Write) -> bool {
    let mut ok = true;
    for case in CASES.iter().filter(|c| only.is_none_or(|n| n == c.name)) {
        match (case.run)(ctx) {
            Ok(()) => {
                let _ = writeln!(out, "ok   {}", case.name);
            }
            Err(e) => {
                ok = false;
                let _ = writeln!(out, "FAIL {}: {e}", case.name);
            }
        }
    }
    ok
}

/// Prints the case names and what each checks.
pub fn list(out: &mut dyn Write) {
    for case in CASES {
        let _ = writeln!(out, "{:<20} {}", case.name, case.about);
    }
}
