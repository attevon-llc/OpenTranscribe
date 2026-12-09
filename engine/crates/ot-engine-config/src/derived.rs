//! The profile of a card no shipped profile names, derived from the measured RTX 3080 Ti profile.
//!
//! The rules are the ones the shipped provisional profiles (`a6000-48g`, `l4-24g`, `a10g-24g`,
//! `t4-16g`) were written by, and `tests/profiles.rs` checks each of those files against this
//! code, so a derived profile and a shipped one cannot follow different rules:
//!
//! - the VRAM budget is the card's NVML total less the driver's share measured on the 3080 Ti
//!   (380 of 12288 MiB), scaled to the card's memory and rounded up;
//! - the decoder count is the 3080 Ti's 3 scaled by SM count from its 80, rounded up;
//! - the embedding runs in TF32 from Ampere on and in FP32 on Turing, which has no TF32;
//! - every other value `defaults.toml` leaves pending (headroom, model weights, workspaces and
//!   batching rows: workload and model sizes, not card sizes) is copied;
//! - the live diarizer's own copy of the speakrs models (`live.diar.workspace_mb`) is kept only
//!   where its lease fits beside the pinned leases and the lazy Whisper; on a smaller card it is
//!   off (0: live ticks share the batch copy), or no recognition job could ever load Whisper.
//!
//! Every derived key is listed `provisional` in `[gpu.class_sources]` and the live slot counts are
//! marked provisional, so the engine warns at start and `/healthz` and `config check` say so.

use std::fmt::Write as _;

use crate::error::ConfigError;
use crate::load::DEFAULTS;
use crate::profile::GpuFacts;
use crate::schema::KernelTier;
use crate::validate::smallest_lane_workspace_mb;

/// The measured profile every derivation starts from.
pub(crate) const BASE: &str = "rtx3080ti-12g";
const BASE_TEXT: &str = include_str!("../../../config/profiles/rtx3080ti-12g.toml");
/// The 3080 Ti's NVML total and the share of it the driver held, MiB (GPU-BUDGET row).
const BASE_TOTAL_MB: u64 = 12_288;
const BASE_DRIVER_MB: u64 = 380;
/// The 3080 Ti's SM count and its measured decoder count (`decode.concurrency`).
const BASE_SMS: u64 = 80;
const BASE_DECODERS: u64 = 3;

const PREFIX: &str = "derived-";

/// What a derived profile is derived from: the card's tier, NVML total memory and SM count.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct DerivedProfile {
    /// The cubin tier of the card's compute capability.
    pub tier: KernelTier,
    /// Total device memory NVML reports, MiB.
    pub total_mb: u64,
    /// Streaming multiprocessors.
    pub sm_count: u32,
}

impl DerivedProfile {
    /// The derivation for a card.
    ///
    /// # Errors
    /// [`ConfigError::Profile`] when no engine image carries cubins for the card's compute
    /// capability; the message names the capability and how to name a profile instead.
    pub fn for_card(card: &GpuFacts, known: &str) -> Result<Self, ConfigError> {
        let (major, minor) = card.compute_capability;
        let tier = KernelTier::from_capability(card.compute_capability).ok_or_else(|| {
            ConfigError::Profile(format!(
                "the card `{}` (compute capability {major}.{minor}, {} MB) matches no shipped \
                 profile, and no engine image carries kernels for compute capability \
                 {major}.{minor}: the CUDA images serve 7.5 (Turing), 8.x (Ampere, Ada), 9.0 \
                 (Hopper) and 12.x (consumer Blackwell); to run on it anyway name a profile with \
                 gpu.profile (or OT_ENGINE__GPU__PROFILE), or `cpu`; known profiles: {known}",
                card.name, card.total_mb,
            ))
        })?;
        Ok(Self {
            tier,
            total_mb: card.total_mb,
            sm_count: card.sm_count,
        })
    }

    /// The profile name, which describes the card: `derived-sm89-24564mib-128sm`.
    #[must_use]
    pub fn name(&self) -> String {
        format!(
            "{PREFIX}{}-{}mib-{}sm",
            self.tier.as_str(),
            self.total_mb,
            self.sm_count
        )
    }

    /// The derivation a [`Self::name`] describes, `None` for any other name.
    #[must_use]
    pub fn parse(name: &str) -> Option<Self> {
        let mut parts = name.strip_prefix(PREFIX)?.split('-');
        let tier = parts.next()?;
        let tier = KernelTier::GPU.into_iter().find(|t| t.as_str() == tier)?;
        let total_mb = parts.next()?.strip_suffix("mib")?.parse().ok()?;
        let sm_count = parts.next()?.strip_suffix("sm")?.parse().ok()?;
        if parts.next().is_some() || sm_count == 0 {
            return None;
        }
        Some(Self {
            tier,
            total_mb,
            sm_count,
        })
    }

    /// `gpu.vram_budget_mb`: the NVML total less the 3080 Ti's driver share, scaled, rounded up.
    #[must_use]
    pub const fn vram_budget_mb(&self) -> u64 {
        self.total_mb
            .saturating_sub((self.total_mb * BASE_DRIVER_MB).div_ceil(BASE_TOTAL_MB))
    }

    /// `decode.concurrency`: the 3080 Ti's decoders scaled by SM count, rounded up.
    #[must_use]
    pub fn decoders(&self) -> u32 {
        let n = (BASE_DECODERS * u64::from(self.sm_count)).div_ceil(BASE_SMS);
        u32::try_from(n).unwrap_or(u32::MAX)
    }

    /// `models.speakrs-community1.embedding_math`: TF32 is an Ampere-and-later mode.
    #[must_use]
    pub const fn embedding_math(&self) -> &'static str {
        match self.tier {
            KernelTier::Sm75 | KernelTier::NoGpu => "fp32",
            _ => "tf32",
        }
    }

    /// The profile layer: the base profile's value of every key `defaults.toml` leaves pending,
    /// the scaled ones replaced by their rule, each typed provisional.
    ///
    /// # Errors
    /// [`ConfigError::Profile`] when the built-in defaults or base profile do not parse, or the
    /// base leaves a pending key unset (a broken build, caught by the crate's tests).
    pub fn profile_text(&self) -> Result<String, ConfigError> {
        let broken = |what: &str| ConfigError::Profile(format!("deriving a profile: {what}"));
        let defaults: toml::Table = DEFAULTS
            .parse()
            .map_err(|e| broken(&format!("defaults.toml: {e}")))?;
        let base: toml::Table = BASE_TEXT
            .parse()
            .map_err(|e| broken(&format!("{BASE}: {e}")))?;
        let mut out = toml::Table::new();
        let mut sources = toml::Table::new();
        for path in pending_paths(&defaults) {
            let key = path.join(".");
            let value = match key.as_str() {
                "gpu.vram_budget_mb" => toml::Value::from(saturating_i64(self.vram_budget_mb())),
                "decode.concurrency" => toml::Value::from(i64::from(self.decoders())),
                "models.speakrs-community1.embedding_math" => self.embedding_math().into(),
                _ => lookup(&base, &path)
                    .cloned()
                    .ok_or_else(|| broken(&format!("{BASE} does not set `{key}`")))?,
            };
            insert(&mut out, &path, value);
            sources.insert(key, "provisional".into());
        }
        if !live_diar_copy_fits(&defaults, &out, self.vram_budget_mb()) {
            let path = ["live".into(), "diar".into(), "workspace_mb".into()];
            insert(&mut out, &path, toml::Value::from(0));
            sources.insert(path.join("."), "provisional".into());
        }
        insert(
            &mut out,
            &["gpu".into(), "kernel_tier".into()],
            self.tier.as_str().into(),
        );
        insert(
            &mut out,
            &["live".into(), "capacity_source".into()],
            "provisional".into(),
        );
        insert(
            &mut out,
            &["gpu".into(), "class_sources".into()],
            sources.into(),
        );
        let mut text = format!(
            "# Derived at start for a card no shipped profile names: {}. PROVISIONAL, derived from \
             the measured {BASE} profile, not measured on this card.\n",
            self.name()
        );
        let body = toml::to_string(&out).map_err(|e| broken(&e.to_string()))?;
        let _ = write!(text, "{body}");
        Ok(text)
    }
}

/// Whether `budget` holds what the budget check sums for the derived values: headroom, the
/// external reservation, the PCM arena, speakrs's pinned lease, the lazy Whisper's smallest lease and the
/// live diarizer's copy (speakrs's weights plus `live.diar.workspace_mb`).
fn live_diar_copy_fits(defaults: &toml::Table, derived: &toml::Table, budget: u64) -> bool {
    let mb = |table: &toml::Table, key: &str| -> u64 {
        let path: Vec<String> = key.split('.').map(str::to_owned).collect();
        lookup(table, &path)
            .and_then(toml::Value::as_integer)
            .and_then(|v| u64::try_from(v).ok())
            .unwrap_or(0)
    };
    let speakrs_weights = mb(derived, "models.speakrs-community1.vram.weights_mb");
    let needed = mb(derived, "gpu.headroom_mb")
        + mb(derived, "gpu.reserved_external_mb")
        + mb(defaults, "gpu.pcm_arena_mb")
        + speakrs_weights
        + mb(derived, "models.speakrs-community1.vram.workspace_mb")
        + mb(derived, "models.whisper-large-v3-turbo.vram.weights_mb")
        + smallest_lane_workspace_mb(
            mb(derived, "models.whisper-large-v3-turbo.vram.workspace_mb"),
            "whisper-large-v3-turbo",
            mb(defaults, "models.whisper-large-v3-turbo.native.lane.groups")
                .try_into()
                .unwrap_or(0),
        )
        + speakrs_weights
        + mb(defaults, "live.diar.workspace_mb");
    needed <= budget
}

fn saturating_i64(v: u64) -> i64 {
    i64::try_from(v).unwrap_or(i64::MAX)
}

/// The key paths a table writes `{ pending = "<row>" }`.
fn pending_paths(table: &toml::Table) -> Vec<Vec<String>> {
    fn walk(table: &toml::Table, path: &mut Vec<String>, found: &mut Vec<Vec<String>>) {
        for (key, child) in table {
            let Some(child) = child.as_table() else {
                continue;
            };
            path.push(key.clone());
            if child.len() == 1 && child.contains_key("pending") {
                found.push(path.clone());
            } else {
                walk(child, path, found);
            }
            path.pop();
        }
    }
    let mut found = Vec::new();
    walk(table, &mut Vec::new(), &mut found);
    found
}

fn lookup<'a>(table: &'a toml::Table, path: &[String]) -> Option<&'a toml::Value> {
    let (last, parents) = path.split_last()?;
    let mut t = table;
    for key in parents {
        t = t.get(key)?.as_table()?;
    }
    t.get(last)
}

fn insert(table: &mut toml::Table, path: &[String], value: toml::Value) {
    let Some((last, parents)) = path.split_last() else {
        return;
    };
    let mut t = table;
    for key in parents {
        let entry = t
            .entry(key.clone())
            .or_insert_with(|| toml::Value::Table(toml::Table::new()));
        if !entry.is_table() {
            *entry = toml::Value::Table(toml::Table::new());
        }
        let Some(next) = entry.as_table_mut() else {
            return;
        };
        t = next;
    }
    t.insert(last.clone(), value);
}
