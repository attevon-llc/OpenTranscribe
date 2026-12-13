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
//! - the device PCM arena (`gpu.pcm_arena_mb`, the base profile's 512) is taken where the budget
//!   holds the pinned speakrs lease, headroom, the arena and the lazy Whisper's smallest lane; a
//!   smaller card keeps 0 (its windows are featurised on the host);
//! - Parakeet v3, the Whisper slot and the live streaming model (`live.streaming.weights_mb`) are
//!   pinned (loaded at start, never evicted for room) on a 24 GB class card (`PINNED_FROM_MB` and
//!   up) whose budget holds every pinned lease, headroom, the arena and the live diarizer's copy;
//!   a smaller card keeps them lazy;
//! - the live diarizer's own copy of the speakrs models (`live.diar.workspace_mb`) is kept only
//!   where its lease fits beside the pinned leases and the lazy Whisper; on a smaller card it is
//!   off (0: live ticks share the batch copy), or no recognition job could ever load Whisper.
//!
//! Every derived key is listed `provisional` in `[gpu.class_sources]` and the live slot counts are
//! marked provisional, so the engine warns at start and `/healthz` and `config check` say so.

use std::fmt::Write as _;

use crate::error::ConfigError;
use crate::lease::WhisperLease;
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

/// NVML total MiB from which Parakeet v3 and the Whisper slot are pinned: a 24 GB class card
/// (nominally 22,888 MiB; the L4 reports 23,034 and the A10G 22,731). Provisional, awaiting a
/// measurement of what pinning buys on such a card (review plan R6).
const PINNED_FROM_MB: u64 = 22_000;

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
        self.profile_text_with(None)
    }

    /// [`Self::profile_text`] over the Whisper slot's real lease: `whisper(device_input)` sizes the
    /// slot's model from its dimensions (`None`: it cannot), with its lane reading the device PCM
    /// arena or host features. The arena, the pinned set and the live diarizer's copy are placed
    /// against that lease, and the slot's `vram` rows carry it, instead of the base profile's rows
    /// (measured for large-v3-turbo's default lane).
    ///
    /// # Errors
    /// As [`Self::profile_text`].
    pub fn profile_text_with(
        &self,
        whisper: Option<&dyn Fn(bool) -> Option<WhisperLease>>,
    ) -> Result<String, ConfigError> {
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
        let place = Placement::of(&defaults, &base, &out, self, whisper);
        let on = |path: [&str; 3],
                  value: toml::Value,
                  sources: &mut toml::Table,
                  out: &mut toml::Table| {
            let path = path.map(String::from);
            insert(out, &path, value);
            sources.insert(path.join("."), "provisional".into());
        };
        if place.arena_mb > 0 {
            let path = ["gpu".into(), "pcm_arena_mb".into()];
            insert(&mut out, &path, saturating_i64(place.arena_mb).into());
            sources.insert(path.join("."), "provisional".into());
        }
        if place.pinned {
            for model in ["parakeet-tdt-0_6b-v3", "whisper-large-v3-turbo"] {
                on(
                    ["models", model, "residency"],
                    "pinned".into(),
                    &mut sources,
                    &mut out,
                );
            }
        }
        if place.pinned {
            on(
                ["live", "streaming", "residency"],
                "pinned".into(),
                &mut sources,
                &mut out,
            );
        }
        if let Some(lease) = place.whisper {
            for (key, value) in [
                ("weights_mb", lease.weights_mb),
                ("workspace_mb", lease.workspace_mb()),
            ] {
                let path = ["models", "whisper-large-v3-turbo", "vram", key].map(String::from);
                insert(&mut out, &path, saturating_i64(value).into());
            }
        }
        if !place.live_copy {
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

/// What the card's budget holds of the optional leases, in the order the budget check sums them:
/// the PCM arena, the pinned Parakeet v3 and Whisper, and the live diarizer's copy of speakrs.
struct Placement {
    arena_mb: u64,
    pinned: bool,
    live_copy: bool,
    /// The Whisper slot's lease the placement was made against, when it could be sized.
    whisper: Option<WhisperLease>,
}

impl Placement {
    fn of(
        defaults: &toml::Table,
        base: &toml::Table,
        derived: &toml::Table,
        card: &DerivedProfile,
        sized: Option<&dyn Fn(bool) -> Option<WhisperLease>>,
    ) -> Self {
        let budget = card.vram_budget_mb();
        let weights = mb(derived, "models.speakrs-community1.vram.weights_mb");
        let whisper_w = mb(derived, "models.whisper-large-v3-turbo.vram.weights_mb");
        let whisper_ws = mb(derived, "models.whisper-large-v3-turbo.vram.workspace_mb");
        // The slot's lease at its lane, and at one group, whether its lane reads the arena or not:
        // from the model's dimensions when the caller sized them, else the base profile's rows.
        let rows = (
            whisper_w + whisper_ws,
            whisper_w
                + smallest_lane_workspace_mb(
                    whisper_ws,
                    "whisper-large-v3-turbo",
                    u32::try_from(mb(
                        defaults,
                        "models.whisper-large-v3-turbo.native.lane.groups",
                    ))
                    .unwrap_or(0),
                ),
        );
        let (on, off) = (
            sized.and_then(|size| size(true)),
            sized.and_then(|size| size(false)),
        );
        let lease = |arena: bool| if arena { on } else { off };
        let figures = |arena: bool| lease(arena).map_or(rows, |l| (l.largest_mb, l.smallest_mb));
        let parakeet = mb(derived, "models.parakeet-tdt-0_6b-v3.vram.weights_mb")
            + mb(derived, "models.parakeet-tdt-0_6b-v3.vram.workspace_mb");
        let live = weights + mb(defaults, "live.diar.workspace_mb");
        let fixed = mb(derived, "gpu.headroom_mb")
            + mb(derived, "gpu.reserved_external_mb")
            + weights
            + mb(derived, "models.speakrs-community1.vram.workspace_mb")
            + mb(defaults, "models.gender.vram.weights_mb")
            + mb(defaults, "models.gender.vram.workspace_mb")
            + live_reserve_mb(defaults);
        let wanted_arena = mb(base, "gpu.pcm_arena_mb");
        let arena_mb = if fixed + wanted_arena + figures(true).1 <= budget {
            wanted_arena
        } else {
            0
        };
        let (whisper_full, whisper_smallest) = figures(arena_mb > 0);
        let streaming = mb(defaults, "live.streaming.weights_mb");
        let pinned = card.total_mb >= PINNED_FROM_MB
            && fixed + arena_mb + live + parakeet + whisper_full + streaming <= budget;
        let live_copy = pinned || fixed + arena_mb + live + whisper_smallest <= budget;
        Self {
            arena_mb,
            pinned,
            live_copy,
            whisper: lease(arena_mb > 0),
        }
    }
}

/// The live reserve the shipped `[live]` section commits (`LiveConfig::reserve_mb`): the reserved
/// sessions (`reserved_streams`, `max_streams` when unset, at most the slots) times
/// `stream_vram_mb`.
fn live_reserve_mb(defaults: &toml::Table) -> u64 {
    let slots = mb(defaults, "live.max_streams")
        + mb(defaults, "live.max_redecode_sessions.parakeet")
        + mb(defaults, "live.max_redecode_sessions.whisper");
    let reserved = lookup(
        defaults,
        &["live".to_owned(), "reserved_streams".to_owned()],
    )
    .and_then(toml::Value::as_integer)
    .and_then(|v| u64::try_from(v).ok())
    .unwrap_or_else(|| mb(defaults, "live.max_streams"));
    reserved.min(slots) * mb(defaults, "live.stream_vram_mb")
}

/// A whole-MiB value of a table, 0 when absent.
fn mb(table: &toml::Table, key: &str) -> u64 {
    let path: Vec<String> = key.split('.').map(str::to_owned).collect();
    lookup(table, &path)
        .and_then(toml::Value::as_integer)
        .and_then(|v| u64::try_from(v).ok())
        .unwrap_or(0)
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
